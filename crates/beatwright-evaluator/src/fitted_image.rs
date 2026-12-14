//! Private exact contain-fit reconstruction for opaque encoded RGBA sources.
//! The bounded subtype preserves binary64 translations or refuses them.
use crate::backing_grid::BackingGrid;
use crate::raster_storage::{RasterFormat, RasterGeometry};
use crate::CancellationToken;

const UNIT: i128 = 1_i128 << 59;
const COORD_LIMIT: i128 = 1_048_576;
const BYTE_LIMIT: u64 = 64 * 1024 * 1024;
const WORK_LIMIT: u64 = 16 * 1024 * 1024;
/// Fixed admission allowance per fitted producer call, separate from inline
/// numeric storage.
pub(crate) const WIDE_POLICY_ALLOWANCE_BYTES: u64 = 16 * 1024;

/// Five base-2^32 limbs hold exactly 160 bits inline. Successful numeric
/// operations use inline storage, and checked error strings may allocate.
/// The temporary multiplication product uses ten inline limbs.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
struct Wide([u32; 5]);
const _: [(); 20] = [(); std::mem::size_of::<Wide>()];
impl Ord for Wide {
    fn cmp(&self, other: &Self) -> std::cmp::Ordering {
        for i in (0..5).rev() {
            let order = self.0[i].cmp(&other.0[i]);
            if order != std::cmp::Ordering::Equal {
                return order;
            }
        }
        std::cmp::Ordering::Equal
    }
}
impl PartialOrd for Wide {
    fn partial_cmp(&self, other: &Self) -> Option<std::cmp::Ordering> {
        Some(self.cmp(other))
    }
}
impl Wide {
    const ZERO: Self = Self([0; 5]);

    fn from_u128(value: u128) -> Self {
        Self(std::array::from_fn(|i| {
            if i < 4 {
                (value >> (i * 32)) as u32
            } else {
                0
            }
        }))
    }

    fn checked_add(self, rhs: Self) -> Result<Self, String> {
        let mut out = [0; 5];
        let mut carry = 0_u64;
        for (i, digit) in out.iter_mut().enumerate() {
            let sum = u64::from(self.0[i]) + u64::from(rhs.0[i]) + carry;
            *digit = sum as u32;
            carry = sum >> 32;
        }
        if carry != 0 {
            return Err("fit wide arithmetic limit".into());
        }
        Ok(Self(out))
    }

    fn checked_mul(self, rhs: Self) -> Result<Self, String> {
        let mut product = [0_u32; 10];
        for i in 0..5 {
            let mut carry = 0_u64;
            for j in 0..5 {
                let k = i + j;
                let sum =
                    u64::from(product[k]) + u64::from(self.0[i]) * u64::from(rhs.0[j]) + carry;
                product[k] = sum as u32;
                carry = sum >> 32;
            }
            product[i + 5] = carry as u32;
            debug_assert_eq!(carry >> 32, 0);
        }
        if product[5..].iter().any(|&digit| digit != 0) {
            return Err("fit wide arithmetic limit".into());
        }
        Ok(Self(product[..5].try_into().unwrap()))
    }

    fn checked_mul_byte(self, rhs: u8) -> Result<Self, String> {
        let mut out = [0; 5];
        let mut carry = 0_u64;
        for (i, digit) in out.iter_mut().enumerate() {
            let product = u64::from(self.0[i]) * u64::from(rhs) + carry;
            *digit = product as u32;
            carry = product >> 32;
        }
        if carry != 0 {
            return Err("fit wide arithmetic limit".into());
        }
        Ok(Self(out))
    }

    fn sub(self, rhs: Self) -> Self {
        debug_assert!(self >= rhs);
        let mut out = [0; 5];
        let mut borrow = 0_i64;
        for (i, digit) in out.iter_mut().enumerate() {
            let difference = i64::from(self.0[i]) - i64::from(rhs.0[i]) - borrow;
            *digit = difference as u32;
            borrow = i64::from(difference < 0);
        }
        debug_assert_eq!(borrow, 0);
        Self(out)
    }
}

fn checked(v: Option<i128>) -> Result<i128, String> {
    v.ok_or_else(|| "fit coordinate overflow".into())
}
fn translation_grid(value: f64) -> Result<i128, String> {
    if !value.is_finite() || value.abs() > COORD_LIMIT as f64 {
        return Err("fit translation outside domain".into());
    }
    let bits = value.to_bits();
    let fraction = bits & ((1_u64 << 52) - 1);
    let exp = ((bits >> 52) & 0x7ff) as i32;
    let (mantissa, shift) = if exp == 0 {
        (fraction, -1015)
    } else {
        ((1_u64 << 52) | fraction, exp - 1016)
    };
    if mantissa == 0 {
        return Ok(0);
    }
    let magnitude = if shift >= 0 {
        let magnitude = (mantissa as i128)
            .checked_shl(shift as u32)
            .ok_or("fit translation overflow")?;
        if magnitude >> shift != mantissa as i128 {
            return Err("fit translation overflow".into());
        }
        magnitude
    } else {
        let right = (-shift) as u32;
        if right >= 64 || mantissa & ((1_u64 << right) - 1) != 0 {
            return Err("fit translation finer than grid".into());
        }
        (mantissa >> right) as i128
    };
    Ok(if bits >> 63 == 0 {
        magnitude
    } else {
        -magnitude
    })
}
fn quantize(numerator: Wide, denominator: Wide) -> Result<u8, String> {
    if denominator == Wide::ZERO {
        return Err("fit channel denominator zero".into());
    }
    // All callers have 0 <= numerator <= 255 * denominator. Search the
    // quotient in that explicit range, then round the exact remainder.
    let mut low = 0_u16;
    let mut high = 256_u16;
    while low + 1 < high {
        let mid = (low + high) / 2;
        if denominator
            .checked_mul_byte(mid as u8)
            .is_ok_and(|v| v <= numerator)
        {
            low = mid;
        } else {
            high = mid;
        }
    }
    let remainder = numerator.sub(denominator.checked_mul_byte(low as u8)?);
    if remainder >= denominator {
        return Err("fit channel overflow".into());
    }
    let complement = denominator.sub(remainder);
    let rounded =
        low + u16::from(remainder > complement || (remainder == complement && low % 2 == 1));
    u8::try_from(rounded).map_err(|_| "fit channel overflow".into())
}
#[derive(Clone, Copy)]
struct Axis {
    n: i128,
    d: i128,
    offset_twice: i128,
    translation: i128,
    edge_den: i128,
    start: i128,
    end: i128,
    sample_den: i128,
    size: u32,
}
impl Axis {
    fn new(
        n: u64,
        d: u64,
        offset_twice: i128,
        translation: f64,
        size: u32,
    ) -> Result<Self, String> {
        if size == 0 || size > 4096 {
            return Err("fit source dimension outside domain".into());
        }
        let n = n as i128;
        let d = d as i128;
        let t = translation_grid(translation)?;
        if t.checked_add((size as i128) * UNIT)
            .is_none_or(|v| v.abs() > COORD_LIMIT * UNIT)
        {
            return Err("fit source coordinate outside domain".into());
        }
        let edge_den = checked(2_i128.checked_mul(d).and_then(|v| v.checked_mul(UNIT)))?;
        let edge = |k: i128| -> Result<i128, String> {
            checked(
                2_i128
                    .checked_mul(n)
                    .and_then(|v| {
                        v.checked_mul(
                            checked(k.checked_mul(UNIT).and_then(|a| a.checked_add(t))).ok()?,
                        )
                    })
                    .and_then(|v| v.checked_add(offset_twice.checked_mul(UNIT)?)),
            )
        };
        let start = edge(0)?;
        let end = edge(size as i128)?;
        let sample_den = checked(2_i128.checked_mul(n).and_then(|v| v.checked_mul(UNIT)))?;
        Ok(Self {
            n,
            d,
            offset_twice,
            translation: t,
            edge_den,
            start,
            end,
            sample_den,
            size,
        })
    }
    fn sample(self, pixel: i128) -> Result<(usize, usize, u128, u128), String> {
        // The source coordinate q is relative to texel centers.
        let center = checked(
            pixel
                .checked_mul(2)
                .and_then(|v| v.checked_add(1))
                .and_then(|v| v.checked_mul(self.d)),
        )?;
        let displacement = checked(
            2_i128
                .checked_mul(self.n)
                .and_then(|v| v.checked_mul(self.translation)),
        )?;
        let q = checked(
            center
                .checked_sub(self.offset_twice)
                .and_then(|v| v.checked_sub(self.n))
                .and_then(|v| v.checked_mul(UNIT))
                .and_then(|v| v.checked_sub(displacement)),
        )?;
        let index = q.div_euclid(self.sample_den);
        let fraction = q.rem_euclid(self.sample_den) as u128;
        let denominator = self.sample_den as u128;
        let clamp = |v: i128| v.clamp(0, self.size as i128 - 1) as usize;
        Ok((
            clamp(index),
            clamp(index + 1),
            denominator - fraction,
            fraction,
        ))
    }
    fn coverage(self, pixel: i128) -> Result<u128, String> {
        let lo = checked(pixel.checked_mul(self.edge_den))?;
        let hi = checked((pixel + 1).checked_mul(self.edge_den))?;
        Ok((hi.min(self.end) - lo.max(self.start)).clamp(0, self.edge_den) as u128)
    }
}

/// Validated geometry and work estimate for one fitted opaque source.
/// Numeric values use fixed inline storage, separate from the scratch lease.
pub(crate) struct FitSample {
    x: Axis,
    y: Axis,
    geometry: RasterGeometry,
    source_width: usize,
    pub(crate) work: u64,
}
impl FitSample {
    pub(crate) fn prepare(
        grid: &BackingGrid,
        source: [u32; 2],
        translation: [f64; 2],
        geometry: RasterGeometry,
    ) -> Result<Self, String> {
        if geometry.format != RasterFormat::Rgba8 {
            return Err("fit destination must be RGBA".into());
        }
        let output = geometry.byte_len()? as u64;
        if source.iter().any(|&v| v == 0 || v > 4096) {
            return Err("fit source dimension outside domain".into());
        }
        let source_bytes = u64::from(source[0]) * u64::from(source[1]) * 4;
        let pixels = u64::from(geometry.width) * u64::from(geometry.height);
        // 32 units/pixel covers four texel reads and bounded integer products.
        // Charge the source digest/opacity checks once at decode.
        let work = pixels
            .checked_mul(32)
            .and_then(|v| v.checked_add(output))
            .ok_or("fit work overflow")?;
        if source_bytes
            .checked_add(output.checked_mul(2).ok_or("fit byte overflow")?)
            .and_then(|v| v.checked_add(WIDE_POLICY_ALLOWANCE_BYTES))
            .is_none_or(|v| v > BYTE_LIMIT)
            || work > WORK_LIMIT
        {
            return Err("fit resource limit".into());
        }
        let backing = grid.backing();
        if [
            geometry.x as i64,
            geometry.y as i64,
            i64::from(geometry.x) + i64::from(geometry.width),
            i64::from(geometry.y) + i64::from(geometry.height),
        ]
        .iter()
        .any(|v| v.abs() > COORD_LIMIT as i64)
        {
            return Err("fit destination coordinate outside domain".into());
        }
        let scale = grid.scale();
        let n = scale.numerator();
        let d = scale.denominator();
        // O is the exact numerator before reduction of O/(2d).
        let ox = i128::from(backing[0]) * d as i128 - i128::from(grid.logical()[0]) * n as i128;
        let oy = i128::from(backing[1]) * d as i128 - i128::from(grid.logical()[1]) * n as i128;
        Ok(Self {
            x: Axis::new(n, d, ox, translation[0], source[0])?,
            y: Axis::new(n, d, oy, translation[1], source[1])?,
            geometry,
            source_width: source[0] as usize,
            work,
        })
    }
    pub(crate) fn render(
        &self,
        source: &[u8],
        output: &mut [u8],
        token: Option<&CancellationToken>,
    ) -> Result<(), String> {
        let check = || {
            if token.is_some_and(CancellationToken::is_cancelled) {
                Err("cancelled".into())
            } else {
                Ok(())
            }
        };
        check()?;
        // Created only inside the admitted producer call, then reused per pixel.
        let rgb_denominator = Wide::from_u128(self.x.sample_den as u128)
            .checked_mul(Wide::from_u128(self.y.sample_den as u128))?;
        let alpha_denominator = Wide::from_u128(self.x.edge_den as u128)
            .checked_mul(Wide::from_u128(self.y.edge_den as u128))?;
        for row in 0..self.geometry.height as usize {
            check()?;
            let py = self.geometry.y as i128 + row as i128;
            let cy = self.y.coverage(py)?;
            if cy == 0 {
                continue;
            }
            let (y0, y1, wy0, wy1) = self.y.sample(py)?;
            for col in 0..self.geometry.width as usize {
                if col % 64 == 0 {
                    check()?;
                }
                let px = self.geometry.x as i128 + col as i128;
                let cx = self.x.coverage(px)?;
                if cx == 0 {
                    continue;
                }
                let (x0, x1, wx0, wx1) = self.x.sample(px)?;
                let weights = [
                    Wide::from_u128(wx0).checked_mul(Wide::from_u128(wy0))?,
                    Wide::from_u128(wx1).checked_mul(Wide::from_u128(wy0))?,
                    Wide::from_u128(wx0).checked_mul(Wide::from_u128(wy1))?,
                    Wide::from_u128(wx1).checked_mul(Wide::from_u128(wy1))?,
                ];
                let positions = [(x0, y0), (x1, y0), (x0, y1), (x1, y1)];
                let base = row * self.geometry.stride as usize + col * 4;
                for channel in 0..3 {
                    let mut sum = Wide::ZERO;
                    for i in 0..4 {
                        sum = sum.checked_add(weights[i].checked_mul_byte(
                            source[(positions[i].1 * self.source_width + positions[i].0) * 4
                                + channel],
                        )?)?;
                    }
                    output[base + channel] = quantize(sum, rgb_denominator)?;
                }
                let alpha_num = Wide::from_u128(cx)
                    .checked_mul(Wide::from_u128(cy))?
                    .checked_mul_byte(255)?;
                output[base + 3] = quantize(alpha_num, alpha_denominator)?;
            }
        }
        check()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::image_sampler::UnitSample;
    use crate::raster_storage::OwnedRasterSource;
    use crate::{ResourceDomain, ResourceLimitsV1, SamplerLimits};
    use num_bigint::BigUint;

    fn oracle(value: Wide) -> BigUint {
        BigUint::from_bytes_le(&value.0.map(u32::to_le_bytes).concat())
    }

    fn fixture_wide(value: &str) -> Wide {
        let parsed = BigUint::parse_bytes(value.trim_start_matches("0x").as_bytes(), 16).unwrap();
        let bytes = parsed.to_bytes_le();
        assert!(bytes.len() <= 20);
        let mut limbs = [0_u32; 5];
        for (i, byte) in bytes.iter().enumerate() {
            limbs[i / 4] |= u32::from(*byte) << (8 * (i % 4));
        }
        Wide(limbs)
    }

    #[test]
    fn independent_wide_arithmetic_vectors() {
        let fixture: serde_json::Value = serde_json::from_str(include_str!(
            "../tests/fixtures/fitted-wide-arithmetic.json"
        ))
        .unwrap();
        for kind in ["add", "multiply"] {
            for case in fixture[kind].as_array().unwrap() {
                let a = fixture_wide(case["a"].as_str().unwrap());
                let b = fixture_wide(case["b"].as_str().unwrap());
                let actual = if kind == "add" {
                    a.checked_add(b)
                } else {
                    a.checked_mul(b)
                };
                if case["overflow"].as_bool().unwrap() {
                    assert!(actual.is_err(), "{kind}: {case}");
                } else {
                    assert_eq!(
                        oracle(actual.unwrap()),
                        BigUint::parse_bytes(
                            case["exact"]
                                .as_str()
                                .unwrap()
                                .trim_start_matches("0x")
                                .as_bytes(),
                            16
                        )
                        .unwrap(),
                        "{kind}: {case}"
                    );
                }
            }
        }
        for case in fixture["quantize"].as_array().unwrap() {
            let numerator = fixture_wide(case["numerator"].as_str().unwrap());
            let denominator = fixture_wide(case["denominator"].as_str().unwrap());
            let actual = quantize(numerator, denominator);
            if case["channel_overflow"].as_bool().unwrap() {
                assert!(actual.is_err(), "{case}");
            } else {
                assert_eq!(
                    u64::from(actual.unwrap()),
                    case["rounded"].as_u64().unwrap(),
                    "{case}"
                );
            }
        }
    }

    #[test]
    fn wide_boundaries_and_quantization() {
        let maximum = Wide([u32::MAX; 5]);
        let one = Wide::from_u128(1);
        assert!(maximum.checked_add(one).is_err());
        assert!(maximum.checked_mul(Wide::from_u128(2)).is_err());
        assert_eq!(maximum.checked_mul(one).unwrap(), maximum);
        assert_eq!(
            Wide::from_u128(u128::MAX).checked_add(one).unwrap().0,
            [0, 0, 0, 0, 1]
        );
        assert_eq!(quantize(Wide::from_u128(1), Wide::from_u128(2)).unwrap(), 0);
        assert_eq!(quantize(Wide::from_u128(3), Wide::from_u128(2)).unwrap(), 2);
        assert_eq!(quantize(Wide::from_u128(5), Wide::from_u128(2)).unwrap(), 2);
        assert_eq!(quantize(Wide::from_u128(7), Wide::from_u128(2)).unwrap(), 4);
        assert_eq!(quantize(Wide::from_u128(255), one).unwrap(), 255);
        assert!(quantize(Wide::from_u128(256), one).is_err());
        assert!(quantize(one, Wide::ZERO).is_err());
    }

    #[test]
    fn wide_products_match_big_integer_oracle() {
        let mut state = 0x931b_b8d7_f033_1871_u64;
        let mut next = || {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            state as u32
        };
        for case in 0..1000 {
            let mut a = Wide(std::array::from_fn(|_| next()));
            let mut b = Wide(std::array::from_fn(|_| next()));
            // Include fitting products as well as rejected full-width products.
            // Varying operand length exercises carry across each limb boundary.
            if case % 2 == 0 {
                let a_limbs = 1 + case % 5;
                let b_limbs = 1 + (case / 5) % (6 - a_limbs);
                a.0[a_limbs..].fill(0);
                b.0[b_limbs..].fill(0);
            }
            let sum = oracle(a) + oracle(b);
            let product = oracle(a) * oracle(b);
            assert_eq!(
                a.checked_add(b).map(oracle).ok(),
                (sum.bits() <= 160).then_some(sum)
            );
            assert_eq!(
                a.checked_mul(b).map(oracle).ok(),
                (product.bits() <= 160).then_some(product)
            );
            let byte = next() as u8;
            let byte_product = oracle(a) * BigUint::from(byte);
            assert_eq!(
                a.checked_mul_byte(byte).map(oracle).ok(),
                (byte_product.bits() <= 160).then_some(byte_product)
            );
        }
    }

    fn geometry() -> RasterGeometry {
        RasterGeometry {
            format: RasterFormat::Rgba8,
            x: -1,
            y: -1,
            width: 5,
            height: 4,
            stride: 24,
        }
    }
    #[test]
    fn exact_translation_admission_preserves_binary64() {
        assert_eq!(translation_grid(0.0).unwrap(), 0);
        assert_eq!(translation_grid(-0.0).unwrap(), 0);
        assert_eq!(translation_grid(0.5).unwrap(), UNIT / 2);
        assert_eq!(translation_grid(-0.5).unwrap(), -UNIT / 2);
        assert_eq!(
            translation_grid(f64::from_bits(0.5_f64.to_bits() - 1)).unwrap(),
            UNIT / 2 - 32
        );
        assert!(translation_grid(2_f64.powi(-60)).is_err());
        assert!(translation_grid(f64::from_bits(1)).is_err());
        assert!(translation_grid(f64::MAX).is_err());
    }
    #[test]
    fn identity_matches_old_unit_bytes_including_hidden_rgb() {
        let grid = BackingGrid::new([5, 4], [5, 4], [3.0, 3.0], 1.5).unwrap();
        let source = [
            20, 50, 90, 255, 220, 90, 11, 255, 31, 180, 205, 255, 111, 5, 75, 255,
        ];
        for tx in [
            0.0,
            0.5,
            -0.5,
            2_f64.powi(-59),
            -2_f64.powi(-59),
            f64::from_bits(0.5_f64.to_bits() - 1),
        ] {
            let translation = [tx, -0.5];
            let fitted = FitSample::prepare(&grid, [2, 2], translation, geometry()).unwrap();
            let unit = UnitSample::prepare(2, 2, translation, geometry()).unwrap();
            let mut a = vec![0; geometry().byte_len().unwrap()];
            let mut b = a.clone();
            fitted.render(&source, &mut a, None).unwrap();
            unit.render(&source, &mut b, None).unwrap();
            assert_eq!(a, b, "translation {translation:?}");
        }
    }
    #[test]
    fn scale_offsets_and_limits_are_admitted_structurally() {
        for (logical, backing) in [([3, 2], [5, 5]), ([5, 4], [3, 3]), ([4, 3], [4, 4])] {
            let grid = BackingGrid::new(logical, backing, [11.0, 7.0], 2.0).unwrap();
            let plan = FitSample::prepare(&grid, [2, 2], [-0.5, 0.5], geometry()).unwrap();
            let mut output = vec![0; geometry().byte_len().unwrap()];
            plan.render(&[255; 16], &mut output, None).unwrap();
            assert!(output.iter().any(|&v| v != 0));
        }
        let grid = BackingGrid::new([1, 1], [1, 1], [1.0, 1.0], 1.0).unwrap();
        assert!(FitSample::prepare(&grid, [4097, 1], [0.0, 0.0], geometry()).is_err());
        assert!(FitSample::prepare(&grid, [1, 1], [2_f64.powi(-60), 0.0], geometry()).is_err());
    }
    #[test]
    fn owned_fit_matches_unit_and_releases_scratch() {
        let domain = ResourceDomain::with_sampler_limits(
            ResourceLimitsV1 {
                plans: 1,
                selections: 1,
                results: 1,
                active_calls: 1,
                plan_wire_bytes: 1,
            },
            SamplerLimits {
                bytes: 100_000,
                work: 100_000,
            },
        )
        .unwrap();
        let source = OwnedRasterSource::decode_cold(&domain, 2, 2, 16, None, |out| {
            out.copy_from_slice(&[
                11, 29, 71, 255, 203, 7, 101, 255, 91, 177, 38, 255, 251, 133, 45, 255,
            ]);
            Ok(())
        })
        .unwrap();
        let grid = BackingGrid::new([5, 4], [5, 4], [5.0, 4.0], 1.0).unwrap();
        let fit = source
            .sample_fit(&domain, &grid, [0.5, 0.5], geometry(), None)
            .unwrap();
        let unit = source
            .sample_unit(&domain, [0.5, 0.5], geometry(), None)
            .unwrap();
        assert_eq!(fit.bytes(), unit.bytes());
        assert_eq!(&fit.bytes()[..4], &[0, 0, 0, 0]);
        drop(fit);
        drop(unit);
        assert_eq!(domain.sampler_snapshot().unwrap().bytes, 16);
    }
    #[test]
    fn independently_generated_fraction_pixels_match_all_fits() {
        let cases: serde_json::Value =
            serde_json::from_str(include_str!("../tests/fixtures/fitted-image.json")).unwrap();
        for case in cases["cases"].as_array().unwrap() {
            let pair = |key: &str| -> [u32; 2] {
                let a = case[key].as_array().unwrap();
                [a[0].as_u64().unwrap() as u32, a[1].as_u64().unwrap() as u32]
            };
            let css = case["css"].as_array().unwrap();
            let grid = BackingGrid::new(
                pair("logical"),
                pair("backing"),
                [css[0].as_f64().unwrap(), css[1].as_f64().unwrap()],
                case["dpr"].as_f64().unwrap(),
            )
            .unwrap();
            let bits = case["translation_bits"].as_array().unwrap();
            let translation = std::array::from_fn(|i| {
                f64::from_bits(u64::from_str_radix(bits[i].as_str().unwrap(), 16).unwrap())
            });
            let dest = &case["destination"];
            let geometry = RasterGeometry {
                format: RasterFormat::Rgba8,
                x: dest["x"].as_i64().unwrap() as i32,
                y: dest["y"].as_i64().unwrap() as i32,
                width: dest["width"].as_u64().unwrap() as u32,
                height: dest["height"].as_u64().unwrap() as u32,
                stride: dest["stride"].as_u64().unwrap() as u32,
            };
            let source: Vec<u8> = case["source_rgba"]
                .as_array()
                .unwrap()
                .iter()
                .map(|v| v.as_u64().unwrap() as u8)
                .collect();
            let expected: Vec<u8> = case["expected_rgba"]
                .as_array()
                .unwrap()
                .iter()
                .map(|v| v.as_u64().unwrap() as u8)
                .collect();
            let plan =
                FitSample::prepare(&grid, pair("source_size"), translation, geometry).unwrap();
            let mut actual = vec![0; geometry.byte_len().unwrap()];
            plan.render(&source, &mut actual, None).unwrap();
            assert_eq!(actual, expected, "{}", case["name"].as_str().unwrap());
        }
    }
}
