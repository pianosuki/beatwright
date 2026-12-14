//! Linear M/V/R/F commands and deviations measured after decimal formatting.
use super::*;
use std::fmt::Write;

fn number(x: f64, digits: usize) -> String {
    if x.abs() < 0.49 * 0.1_f64.powi(digits as i32) {
        return "0".into();
    }
    let mut s = format!("{x:.digits$}");
    if digits != 0 && s.ends_with('0') {
        let len = s.trim_end_matches('0').trim_end_matches('.').len();
        s.truncate(len);
    }
    s
}

fn decimal(x: f64, digits: usize, margin: f64, positive: bool) -> String {
    if margin > 0. {
        let mut unit = 1.;
        for i in 0..digits {
            let value = (x * unit).round() / unit;
            if (x - value).abs() <= margin && (!positive || value > 0.) {
                return number(value, i);
            }
            unit *= 10.;
        }
    }
    number(x, digits)
}

struct Format<'a> {
    tolerance: &'a Tolerance,
    output: &'a Output,
    windows: &'a [Interval],
    unit: f64,
    margin: f64,
}

impl Format<'_> {
    fn scale(&self, size: f64, padding: f64, texture: u32) -> String {
        let t = texture as f64;
        let q = self.tolerance.pixels;
        let base = self.unit * t;
        let value = (size * padding / base).max(0.0001);
        let places = if self.output.compact
            && q > 1.
            && texture < 600
            && size > 0.0015 * t
            && value > 0.0005
        {
            3
        } else {
            4
        };
        let margin = if self.output.trim {
            0.32_f64.min(0.15 * q).min(size * 0.022)
        } else {
            0.
        };
        decimal(value, places, margin * (padding / base), true)
    }

    fn format(&self, channel: Property, v: Pose) -> String {
        let q = self.tolerance.pixels;
        match channel {
            Move => {
                let places = if self.output.compact && self.tolerance.limit(v, self.windows) > 1.75
                {
                    0
                } else {
                    1
                };
                let slack = if self.output.trim {
                    0.21_f64.min(q * 0.11)
                } else {
                    0.
                };
                let x = decimal(
                    (v.center[0] - self.margin) / self.unit,
                    places,
                    slack,
                    false,
                );
                let y = decimal(v.center[1] / self.unit, places, slack, false);
                format!("{x},{y}")
            }
            Size => {
                let x = self.scale(v.size[0], self.output.padding.0, self.output.texture.0);
                let y = self.scale(v.size[1], self.output.padding.1, self.output.texture.1);
                format!("{x},{y}")
            }
            Turn => {
                let margin = if self.output.trim {
                    0.006_f64.min(0.48_f64.min(q * 0.24) / self.tolerance.diameter(v).max(1.))
                } else {
                    0.
                };
                decimal(
                    v.angle,
                    if self.output.compact && q > 0.85 {
                        3
                    } else {
                        4
                    },
                    margin,
                    false,
                )
            }
            Fade => number(v.opacity, 2),
        }
    }

    fn read(&self, property: Property, text: &str) -> Result<Pair> {
        let mut fields = text.split(',');
        let mut read = || {
            fields
                .next()
                .and_then(|s| s.parse::<f64>().ok())
                .filter(|v| v.is_finite())
                .ok_or("Could not decode a fitted sprite value")
        };
        Ok(match property {
            Move => [read()? * self.unit + self.margin, read()? * self.unit],
            Size => {
                let (a, b) = (read()?, read()?);
                if a <= 0. || b <= 0. {
                    return Err("A fitted scale collapsed to zero");
                }
                [
                    a * self.unit * self.output.texture.0 as f64 / self.output.padding.0,
                    b * self.unit * self.output.texture.1 as f64 / self.output.padding.1,
                ]
            }
            Turn | Fade => [read()?, 0.],
        })
    }
}

fn measure(
    original: &[Pose],
    range: std::ops::RangeInclusive<usize>,
    a: Pair,
    b: Pair,
    property: Property,
    errors: &mut [f64; 6],
) {
    let start = original[*range.start()].at;
    let end = original[*range.end()].at;
    for v in &original[range] {
        let u = f64::from(v.at - start) / f64::from(end - start);
        let at = |axis: usize| a[axis] + (b[axis] - a[axis]) * u;
        let mut check = |i: usize, err: f64| errors[i] = errors[i].max(err.abs());
        match property {
            Move => {
                check(0, at(0) - v.center[0]);
                check(1, at(1) - v.center[1]);
            }
            Size => {
                check(2, at(0) - v.size[0]);
                check(3, at(1) - v.size[1]);
            }
            Turn => check(4, at(0) - v.angle),
            Fade => check(5, at(0) - v.opacity),
        }
    }
}

pub(super) fn commands(
    original: &[Pose],
    poses: &[Pose],
    series: &[Vec<Key>; 4],
    tolerance: &Tolerance,
    output: &Output,
    windows: &[Interval],
) -> Result<Fit> {
    let unit = output.canvas.1 as f64 / 480.;
    let format = Format {
        tolerance,
        output,
        windows,
        unit,
        margin: (output.canvas.0 as f64 - 640. * unit) * 0.5,
    };
    let mut data = String::new();
    let mut counts = [0; 4];
    let mut errors = [0.; 6];
    for (i, (property, code)) in [(Move, 'M'), (Size, 'V'), (Turn, 'R'), (Fade, 'F')]
        .into_iter()
        .enumerate()
    {
        let keys = &series[i];
        if keys.is_empty() {
            measure(
                original,
                0..=poses.len() - 1,
                [0.; 2],
                [0.; 2],
                property,
                &mut errors,
            );
            continue;
        }
        let mut prev = format.format(property, poses[0]);
        let mut a = format.read(property, &prev)?;
        for (j, pair) in keys.windows(2).enumerate() {
            let (lo, hi) = (pair[0].index, pair[1].index);
            let next = format.format(property, poses[hi]);
            let b = format.read(property, &next)?;
            measure(original, lo..=hi, a, b, property, &mut errors);
            // Identical consecutive values hold until the next command.
            // Fade spans also define the sprite's lifetime.
            if j == 0 || prev != next || property == Fade {
                write!(data, " {code},0,{},{},{}", poses[lo].at, poses[hi].at, prev).unwrap();
                if !(output.shorten && prev == next && matches!(property, Turn | Fade)) {
                    data.push(',');
                    data.push_str(&next);
                }
                data.push_str("\r\n");
                counts[i] += 1;
            }
            prev = next;
            a = b;
        }
    }
    Ok(Fit {
        data: data.into_bytes(),
        counts,
        errors,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn decimal_policy_respects_a_positive_scale_and_rounds_ties_to_even() {
        assert_eq!(decimal(0.0001, 4, 0.1, true), "0.0001");
        assert_eq!(number(23.25, 1), "23.2");
        assert_eq!(number(-0.00001, 4), "0");
        assert_eq!(decimal(120.02, 3, 0.02, false), "120");
        assert_eq!(decimal(-15.5, 3, 0.5, false), "-16");
    }
}
