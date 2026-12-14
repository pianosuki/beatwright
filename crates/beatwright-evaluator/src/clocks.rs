use crate::runtime::{CancellationToken, EvaluationError, PreparationPhase};
use crate::*;

fn bounded(n: BigInt) -> Result<BigInt, String> {
    if n.bits() > 16_384 {
        Err("resource_limit: intermediate exact rational exceeds 16384 bits".into())
    } else {
        Ok(n)
    }
}
pub(crate) fn add(a: R, b: R) -> Result<R, String> {
    let left = bounded(a.numer() * b.denom())?;
    let right = bounded(b.numer() * a.denom())?;
    let n = bounded(left + right)?;
    let d = bounded(a.denom() * b.denom())?;
    checked(R::new(n, d))
}
pub(crate) fn sub(a: R, b: R) -> Result<R, String> {
    let left = bounded(a.numer() * b.denom())?;
    let right = bounded(b.numer() * a.denom())?;
    let n = bounded(left - right)?;
    let d = bounded(a.denom() * b.denom())?;
    checked(R::new(n, d))
}
pub(crate) fn mul(a: R, b: R) -> Result<R, String> {
    let n = bounded(a.numer() * b.numer())?;
    let d = bounded(a.denom() * b.denom())?;
    checked(R::new(n, d))
}
pub(crate) fn div(a: R, b: R) -> Result<R, String> {
    if b.is_zero() {
        return Err("division by zero in exact clock".into());
    }
    let n = bounded(a.numer() * b.denom())?;
    let d = bounded(a.denom() * b.numer())?;
    checked(R::new(n, d))
}

#[derive(Clone)]
pub(crate) struct Axis {
    times: Vec<R>,
    rates: Vec<R>,
    positions: Vec<R>,
}
impl Axis {
    fn new_with_token(
        times: Vec<R>,
        rates: Vec<R>,
        token: &CancellationToken,
    ) -> Result<Self, EvaluationError> {
        if times.is_empty() || times.len() != rates.len() || rates.iter().any(|x| x <= &R::zero()) {
            return Err("invalid tempo axis".into());
        }
        let mut positions = vec![R::zero()];
        for i in 1..times.len() {
            token.checkpoint(PreparationPhase::ClockAndIndex)?;
            if times[i] <= times[i - 1] {
                return Err("duplicate or unordered tempo anchor".into());
            }
            positions.push(add(
                positions[i - 1].clone(),
                mul(
                    sub(times[i].clone(), times[i - 1].clone())?,
                    rates[i - 1].clone(),
                )?,
            )?);
        }
        Ok(Self {
            times,
            rates,
            positions,
        })
    }
    fn coordinate(&self, time: &R) -> Result<R, String> {
        let i = self.times.partition_point(|x| x <= time).saturating_sub(1);
        add(
            self.positions[i].clone(),
            mul(
                sub(time.clone(), self.times[i].clone())?,
                self.rates[i].clone(),
            )?,
        )
    }
    fn time(&self, coordinate: &R) -> Result<R, String> {
        let i = self
            .positions
            .partition_point(|x| x <= coordinate)
            .saturating_sub(1);
        add(
            self.times[i].clone(),
            div(
                sub(coordinate.clone(), self.positions[i].clone())?,
                self.rates[i].clone(),
            )?,
        )
    }
}

#[derive(Clone)]
pub(crate) struct TempoAxis {
    quarters: Axis,
    pulses: Option<Axis>,
    first_tempo: R,
    last_tempo: R,
    first_meter: Option<R>,
    before: bool,
    after: bool,
}
impl TempoAxis {
    #[cfg(test)]
    pub(crate) fn new(tempo: &Tempo) -> Result<Self, String> {
        Self::new_with_token(tempo, &CancellationToken::new()).map_err(|e| e.to_string())
    }
    pub(crate) fn new_with_token(
        tempo: &Tempo,
        token: &CancellationToken,
    ) -> Result<Self, EvaluationError> {
        token.checkpoint(PreparationPhase::ClockAndIndex)?;
        if tempo.tempos.is_empty() {
            return Err("tempo map requires a tempo event".into());
        }
        let mut times = Vec::new();
        let mut rates = Vec::new();
        let mut quarter_durations = Vec::new();
        for event in &tempo.tempos {
            token.checkpoint(PreparationPhase::ClockAndIndex)?;
            let t = event.at_ms.parse()?;
            let q = event.quarter_ms.parse()?;
            if q <= R::zero() || times.last().is_some_and(|last| last >= &t) {
                return Err("invalid tempo event".into());
            }
            times.push(t);
            rates.push(div(R::from_integer(1.into()), q.clone())?);
            quarter_durations.push(q);
        }
        let quarters = Axis::new_with_token(times.clone(), rates.clone(), token)?;
        let mut meter_times = Vec::new();
        let mut meter_denominators = Vec::new();
        for event in &tempo.meters {
            token.checkpoint(PreparationPhase::ClockAndIndex)?;
            let t = event.at_ms.parse()?;
            if meter_times.last().is_some_and(|last| last >= &t) {
                return Err("invalid meter event".into());
            }
            let n = canonical_positive(&event.numerator)?;
            let d = canonical_positive(&event.denominator)?;
            if n.is_zero() || d.is_zero() {
                return Err("invalid meter event".into());
            }
            meter_times.push(t);
            meter_denominators.push(R::from_integer(d));
        }
        let pulses = if meter_times.is_empty() {
            None
        } else {
            let mut knots = times.clone();
            knots.extend(meter_times.iter().cloned());
            knots.sort();
            knots.dedup();
            let mut pulse_rates = Vec::new();
            for knot in &knots {
                token.checkpoint(PreparationPhase::ClockAndIndex)?;
                let ti = times.partition_point(|x| x <= knot).saturating_sub(1);
                let mi = meter_times.partition_point(|x| x <= knot).saturating_sub(1);
                pulse_rates.push(div(
                    div(meter_denominators[mi].clone(), R::from_integer(4.into()))?,
                    quarter_durations[ti].clone(),
                )?);
            }
            Some(Axis::new_with_token(knots, pulse_rates, token)?)
        };
        token.checkpoint(PreparationPhase::ClockAndIndex)?;
        Ok(Self {
            first_tempo: times[0].clone(),
            last_tempo: times.last().unwrap().clone(),
            first_meter: meter_times.first().cloned(),
            quarters,
            pulses,
            before: tempo.extrapolate_before,
            after: tempo.extrapolate_after,
        })
    }
    fn axis(&self, unit: &str) -> Result<&Axis, String> {
        match unit {
            "quarters" => Ok(&self.quarters),
            "pulses" => self
                .pulses
                .as_ref()
                .ok_or("written-pulse operation requires meter events".into()),
            _ => Err("invalid musical unit".into()),
        }
    }
    fn coverage(&self, time: &R, unit: &str) -> Result<(), String> {
        if !self.before
            && (time < &self.first_tempo
                || (unit == "pulses" && self.first_meter.as_ref().is_some_and(|m| time < m)))
        {
            return Err(format!(
                "{unit} operation precedes declared tempo or meter coverage"
            ));
        }
        if !self.after && time > &self.last_tempo {
            return Err(format!("{unit} operation exceeds declared tempo coverage"));
        }
        Ok(())
    }
    pub(crate) fn offset(&self, start: &R, value: &R, unit: &str) -> Result<R, String> {
        let axis = self.axis(unit)?;
        self.coverage(start, unit)?;
        let target = add(axis.coordinate(start)?, value.clone())?;
        let end = axis.time(&target)?;
        self.coverage(&end, unit)?;
        Ok(end)
    }
    pub(crate) fn between(&self, start: &R, end: &R) -> Result<R, String> {
        self.coverage(start, "quarters")?;
        self.coverage(end, "quarters")?;
        sub(
            self.quarters.coordinate(end)?,
            self.quarters.coordinate(start)?,
        )
    }
}
fn canonical_positive(s: &str) -> Result<BigInt, String> {
    if s.is_empty()
        || s.len() > 1235
        || !s.bytes().all(|b| b.is_ascii_digit())
        || (s.len() > 1 && s.starts_with('0'))
    {
        return Err("invalid meter integer".into());
    }
    let v: BigInt = s.parse().map_err(|_| "invalid meter integer")?;
    if v.is_zero() || v.bits() > 4096 {
        return Err("invalid meter integer".into());
    }
    Ok(v)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn raw_products_are_checked_before_rational_reduction() {
        let p = BigInt::from(1) << 8192usize;
        let q = BigInt::from(1) << 8191usize;
        let a = R::new(BigInt::from(1), p);
        let b = R::new(BigInt::from(1), q);
        assert!(add(a, b).is_ok());

        let x = R::new(
            (BigInt::from(1) << 8193usize) - 1,
            (BigInt::from(1) << 8191usize) - 1,
        );
        let y = R::new(
            (BigInt::from(1) << 8192usize) - 2,
            (BigInt::from(1) << 8191usize) + 1,
        );
        assert!(mul(x, y).unwrap_err().contains("resource_limit"));
    }
    #[test]
    fn axis_uses_right_hand_knot_and_checks_both_coverage_endpoints() {
        let rat = |n: i32| Rat {
            numerator: n.to_string(),
            denominator: "1".into(),
        };
        let tempo = Tempo {
            id: "t".into(),
            tempos: vec![
                TempoEvent {
                    at_ms: rat(0),
                    quarter_ms: rat(100),
                },
                TempoEvent {
                    at_ms: rat(100),
                    quarter_ms: rat(50),
                },
            ],
            meters: vec![
                MeterEvent {
                    at_ms: rat(0),
                    numerator: "4".into(),
                    denominator: "4".into(),
                },
                MeterEvent {
                    at_ms: rat(50),
                    numerator: "3".into(),
                    denominator: "8".into(),
                },
            ],
            extrapolate_before: false,
            extrapolate_after: false,
            context: vec![],
        };
        let axis = TempoAxis::new(&tempo).unwrap();
        assert_eq!(
            axis.between(&R::from_integer(0.into()), &R::from_integer(100.into()))
                .unwrap(),
            R::from_integer(1.into())
        );
        assert_eq!(
            axis.offset(
                &R::from_integer(50.into()),
                &R::from_integer(1.into()),
                "pulses"
            )
            .unwrap(),
            R::from_integer(100.into())
        );
        assert!(axis
            .offset(
                &R::from_integer(100.into()),
                &R::from_integer(1.into()),
                "quarters"
            )
            .is_err());
    }
}
