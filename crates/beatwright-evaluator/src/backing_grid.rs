//! Exact preview geometry metadata. Fitted image sampling requires a separate operator.
use num_bigint::BigInt;
use num_rational::BigRational;

/// Nonnegative reduced rational used for integer-dimension contain fits.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct GridRatio {
    numerator: u64,
    denominator: u64,
}
impl GridRatio {
    fn new(mut numerator: u64, mut denominator: u64) -> Self {
        let (mut a, mut b) = (numerator, denominator);
        while b != 0 {
            (a, b) = (b, a % b);
        }
        numerator /= a;
        denominator /= a;
        Self {
            numerator,
            denominator,
        }
    }
    pub fn numerator(self) -> u64 {
        self.numerator
    }
    pub fn denominator(self) -> u64 {
        self.denominator
    }
    pub fn exact(self) -> BigRational {
        BigRational::new(BigInt::from(self.numerator), BigInt::from(self.denominator))
    }
}

/// Supply logical canvas, CSS presentation and backing dimensions separately.
/// Read backing dimensions from the allocated surface even if CSS * DPR differs.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct BackingGrid {
    logical: [u32; 2],
    backing: [u32; 2],
    css_bits: [u64; 2],
    dpr_bits: u64,
    scale: GridRatio,
    offset: [GridRatio; 2],
}
impl BackingGrid {
    pub fn new(
        logical: [u32; 2],
        backing: [u32; 2],
        css: [f64; 2],
        dpr: f64,
    ) -> Result<Self, String> {
        // Bounds keep contain-fit products within u64 and one RGBA backing <=64MiB.
        if logical
            .iter()
            .chain(backing.iter())
            .any(|&v| v == 0 || v > 4096)
        {
            return Err("grid dimensions must be in 1..4096".into());
        }
        if css
            .iter()
            .any(|v| !v.is_finite() || *v <= 0.0 || *v > 65536.0)
            || !dpr.is_finite()
            || dpr <= 0.0
            || dpr > 16.0
        {
            return Err("invalid CSS dimensions or DPR".into());
        }
        let [lw, lh] = logical.map(u64::from);
        let [bw, bh] = backing.map(u64::from);
        let scale = if bw * lh <= bh * lw {
            GridRatio::new(bw, lw)
        } else {
            GridRatio::new(bh, lh)
        };
        let n = scale.numerator;
        let d = scale.denominator;
        let offset = [
            GridRatio::new(bw * d - lw * n, 2 * d),
            GridRatio::new(bh * d - lh * n, 2 * d),
        ];
        Ok(Self {
            logical,
            backing,
            css_bits: css.map(f64::to_bits),
            dpr_bits: dpr.to_bits(),
            scale,
            offset,
        })
    }
    pub fn logical(&self) -> [u32; 2] {
        self.logical
    }
    pub fn backing(&self) -> [u32; 2] {
        self.backing
    }
    pub fn css(&self) -> [f64; 2] {
        self.css_bits.map(f64::from_bits)
    }
    pub fn dpr(&self) -> f64 {
        f64::from_bits(self.dpr_bits)
    }
    pub fn scale(&self) -> GridRatio {
        self.scale
    }
    pub fn offset(&self) -> [GridRatio; 2] {
        self.offset
    }
    pub fn rgba_bytes(&self) -> u64 {
        u64::from(self.backing[0]) * u64::from(self.backing[1]) * 4
    }

    /// Exact authored binary64 point mapping, with no device-grid rounding.
    /// Fractions can require >1074 bits. This bounded operation does not allocate pixels.
    pub fn map_point(&self, point: [f64; 2]) -> Result<[BigRational; 2], String> {
        Ok([
            self.scale.exact() * exact_f64(point[0])? + self.offset[0].exact(),
            self.scale.exact() * exact_f64(point[1])? + self.offset[1].exact(),
        ])
    }

    /// The opaque unit sampler requires a scale of 1, even with fitted metadata.
    pub fn require_unit_sampler(&self) -> Result<(), String> {
        if self.scale != GridRatio::new(1, 1) {
            return Err("fitted scale is not qualified by the unit sampler".into());
        }
        Ok(())
    }
}

fn exact_f64(value: f64) -> Result<BigRational, String> {
    if !value.is_finite() {
        return Err("authored point must be finite".into());
    }
    let bits = value.to_bits();
    let exponent = ((bits >> 52) & 0x7ff) as i32;
    let fraction = bits & ((1u64 << 52) - 1);
    let (mantissa, power) = if exponent == 0 {
        (fraction, -1074)
    } else {
        ((1u64 << 52) | fraction, exponent - 1075)
    };
    let mut numerator = BigInt::from(mantissa);
    if bits >> 63 != 0 {
        numerator = -numerator;
    }
    Ok(if power >= 0 {
        BigRational::from_integer(numerator << power as usize)
    } else {
        BigRational::new(numerator, BigInt::from(1u8) << (-power) as usize)
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    fn r(n: i64, d: i64) -> BigRational {
        BigRational::new(n.into(), d.into())
    }
    #[test]
    fn fractional_letterbox_is_exact_and_scale_is_refused() {
        let fit = BackingGrid::new([3, 2], [5, 5], [3.25, 3.5], 1.5).unwrap();
        assert_eq!(fit.scale().exact(), r(5, 3));
        assert_eq!(fit.offset().map(GridRatio::exact), [r(0, 1), r(5, 6)]);
        assert_eq!(fit.map_point([-0.5, 2.0]).unwrap(), [r(-5, 6), r(25, 6)]);
        assert!(fit.require_unit_sampler().is_err());
        assert_eq!(fit.rgba_bytes(), 100);
    }
    #[test]
    fn css_and_dpr_do_not_change_allocated_grid_or_authored_geometry() {
        for dpr in [1.0, 1.5, 2.0] {
            let a = BackingGrid::new([960, 540], [480, 301], [311.25, 190.5], dpr).unwrap();
            let b = BackingGrid::new([960, 540], [480, 301], [999.125, 700.0], dpr).unwrap();
            assert_eq!(a.scale(), b.scale());
            assert_eq!(a.offset(), b.offset());
            assert_eq!(a.logical(), [960, 540]);
            assert_eq!(a.backing(), [480, 301]);
            assert_eq!(a.offset()[1].exact(), r(31, 2));
            assert_eq!(a.css(), [311.25, 190.5]);
            assert_eq!(a.dpr(), dpr);
            assert!(a.require_unit_sampler().is_err());
        }
        BackingGrid::new([3, 2], [3, 3], [3.0, 3.0], 1.0)
            .unwrap()
            .require_unit_sampler()
            .unwrap();
    }
    #[test]
    fn authored_bits_survive_subnormal_and_large_finite_values() {
        let fit = BackingGrid::new([3, 2], [5, 5], [1.0, 1.0], 1.0).unwrap();
        let tiny = f64::from_bits(1);
        let result = fit.map_point([tiny, -f64::MAX]).unwrap();
        assert_eq!(
            result[0],
            r(5, 3) / BigRational::from_integer(BigInt::from(1u8) << 1074)
        );
        assert_eq!(
            (result[1].clone() - r(5, 6)) / r(5, 3),
            exact_f64(-f64::MAX).unwrap()
        );
        assert!(fit.map_point([f64::INFINITY, 0.0]).is_err());
        assert!(fit.map_point([0.0, f64::NAN]).is_err());
    }
    #[test]
    fn invalid_surfaces_and_css_are_rejected() {
        for dimensions in [[0, 1], [4097, 1], [u32::MAX, u32::MAX]] {
            assert!(BackingGrid::new(dimensions, [1, 1], [1.0, 1.0], 1.0).is_err());
            assert!(BackingGrid::new([1, 1], dimensions, [1.0, 1.0], 1.0).is_err());
        }
        for value in [0.0, -0.0, -1.0, f64::INFINITY, f64::NAN, 65537.0] {
            assert!(BackingGrid::new([1, 1], [1, 1], [value, 1.0], 1.0).is_err());
        }
        for dpr in [0.0, -1.0, 17.0, f64::INFINITY, f64::NAN] {
            assert!(BackingGrid::new([1, 1], [1, 1], [1.0, 1.0], dpr).is_err());
        }
    }
}
