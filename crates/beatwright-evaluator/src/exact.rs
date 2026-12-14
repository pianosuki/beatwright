use crate::*;
pub(crate) type R = BigRational;

#[derive(Clone, Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Rat {
    pub(crate) numerator: String,
    pub(crate) denominator: String,
}
impl Rat {
    pub(crate) fn parse(&self) -> Result<R, String> {
        fn decimal(s: &str, negative: bool) -> Result<BigInt, String> {
            let digits = if negative {
                s.strip_prefix('-').unwrap_or(s)
            } else {
                s
            };
            if digits.is_empty()
                || digits.len() > 1235
                || !digits.bytes().all(|b| b.is_ascii_digit())
                || (digits.len() > 1 && digits.starts_with('0'))
                || (s.starts_with('-') && (digits == "0" || !negative))
            {
                return Err("noncanonical exact decimal".into());
            }
            let n = s.parse::<BigInt>().map_err(|_| "invalid exact decimal")?;
            if n.bits() > 4096 {
                return Err("exact component exceeds 4096 bits".into());
            }
            Ok(n)
        }
        let n = decimal(&self.numerator, true)?;
        let d = decimal(&self.denominator, false)?;
        if d <= BigInt::zero() {
            return Err("denominator must be positive".into());
        }
        let r = R::new(n.clone(), d.clone());
        if *r.numer() != n || *r.denom() != d {
            return Err("exact rational is not reduced".into());
        }
        Ok(r)
    }
}
pub(crate) fn checked(r: R) -> Result<R, String> {
    if r.numer().bits() > 16_384 || r.denom().bits() > 16_384 {
        Err("resource_limit: intermediate exact rational exceeds 16384 bits".into())
    } else {
        Ok(r)
    }
}
pub(crate) fn bits(s: &str) -> Result<f64, String> {
    if s.len() != 16
        || !s
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
    {
        return Err("invalid IEEE bit field".into());
    }
    let b = u64::from_str_radix(s, 16).map_err(|_| "invalid IEEE bit field")?;
    let f = f64::from_bits(b);
    if !f.is_finite() {
        return Err("nonfinite geometry".into());
    }
    Ok(f)
}
pub(crate) fn hex(f: f64) -> Result<String, String> {
    if f.is_finite() {
        Ok(format!("{:016x}", f.to_bits()))
    } else {
        Err("nonfinite geometry result".into())
    }
}
