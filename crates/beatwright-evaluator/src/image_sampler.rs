//! Private, bounded sampler for diagnostics, outside the production render path.
use serde::Deserialize;

const COORD_LIMIT: f64 = 1_048_576.0;
const BYTE_LIMIT: usize = 64 * 1024 * 1024;
const WORK_LIMIT: usize = 16 * 1024 * 1024;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Rect {
    x: i32,
    y: i32,
    width: u32,
    height: u32,
    stride: usize,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Limits {
    max_bytes: u64,
    max_work: u64,
    #[serde(default)]
    parent_bytes: u64,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Descriptor {
    source_width: u32,
    source_height: u32,
    source_sha256: String,
    color_space: String,
    alpha: String,
    transform: [f64; 6],
    opacity: f64,
    destination: Rect,
    limits: Limits,
}

// Structural estimate used before sampler source scans or output allocation.
pub(crate) fn session_cost(
    metadata: &[u8],
    source_len: usize,
    width: u32,
    height: u32,
) -> Result<(usize, usize), String> {
    if metadata.len() > 16_384 {
        return Err("descriptor too large".into());
    }
    let d: Descriptor = serde_json::from_slice(metadata).map_err(|e| e.to_string())?;
    let expected = checked_size(d.source_width, d.source_height, 4)?;
    let row = (d.destination.width as usize)
        .checked_mul(4)
        .ok_or("row overflow")?;
    let output = d
        .destination
        .stride
        .checked_mul(d.destination.height as usize)
        .ok_or("output overflow")?;
    let pixels = checked_size(d.destination.width, d.destination.height, 1)?;
    if source_len != expected
        || d.source_width != width
        || d.source_height != height
        || d.destination.stride < row
        || output > BYTE_LIMIT
    {
        return Err("invalid size or resource limit".into());
    }
    let work = pixels
        .checked_mul(4)
        .and_then(|v| v.checked_add(source_len.checked_mul(2)?))
        .and_then(|v| v.checked_add(output))
        .and_then(|v| v.checked_add(metadata.len().checked_mul(2)?))
        .ok_or("work overflow")?;
    if work > WORK_LIMIT {
        return Err("invalid size or resource limit".into());
    }
    Ok((output, work))
}

fn checked_size(w: u32, h: u32, channels: usize) -> Result<usize, String> {
    (w as usize)
        .checked_mul(h as usize)
        .and_then(|v| v.checked_mul(channels))
        .ok_or_else(|| "size overflow".into())
}
// Translation is admitted only when exactly representable on this fixed grid.
// Squared weights and their 255-scaled sums fit in u128 (at most 2^126).
const UNIT: i128 = 1_i128 << 59;
const AREA: u128 = 1_u128 << 118;
fn grid(v: f64) -> Result<i128, String> {
    let scaled = v * UNIT as f64;
    if !scaled.is_finite() || scaled.fract() != 0.0 {
        return Err("translation finer than diagnostic grid".into());
    }
    Ok(scaled as i128)
}
fn quantize(numerator: u128) -> u8 {
    let quotient = numerator / AREA;
    let remainder = numerator % AREA;
    (quotient + u128::from(remainder > AREA / 2 || (remainder == AREA / 2 && quotient % 2 == 1)))
        as u8
}
fn overlap(pixel: i128, start: i128, end: i128) -> u128 {
    ((pixel + UNIT).min(end) - pixel.max(start)).clamp(0, UNIT) as u128
}

fn unit_coordinates(
    source_width: u32,
    source_height: u32,
    destination: &Rect,
    tx: f64,
    ty: f64,
) -> Result<(i128, i128, i128, i128), String> {
    let x0 = destination.x as f64;
    let y0 = destination.y as f64;
    let x1 = x0 + destination.width as f64;
    let y1 = y0 + destination.height as f64;
    let right = tx + source_width as f64;
    let bottom = ty + source_height as f64;
    if [x0, y0, x1, y1, tx, ty, right, bottom]
        .iter()
        .any(|v| !v.is_finite() || v.abs() > COORD_LIMIT)
    {
        return Err("coordinate outside diagnostic domain".into());
    }
    let tx_grid = grid(tx)?;
    let ty_grid = grid(ty)?;
    let right_grid = tx_grid + source_width as i128 * UNIT;
    let bottom_grid = ty_grid + source_height as i128 * UNIT;
    let bound = COORD_LIMIT as i128 * UNIT;
    if [tx_grid, ty_grid, right_grid, bottom_grid]
        .iter()
        .any(|v| v.abs() > bound)
    {
        return Err("coordinate outside diagnostic domain".into());
    }
    Ok((tx_grid, ty_grid, right_grid, bottom_grid))
}

fn render_unit(
    source: &[u8],
    source_width: u32,
    source_height: u32,
    destination: &Rect,
    coordinates: (i128, i128, i128, i128),
    output: &mut [u8],
    check: &mut impl FnMut() -> Result<(), String>,
) -> Result<(), String> {
    let (tx_grid, ty_grid, right_grid, bottom_grid) = coordinates;
    for y in 0..destination.height as usize {
        check()?;
        let gy = (destination.y as i128 + y as i128) * UNIT;
        let cy = overlap(gy, ty_grid, bottom_grid);
        for x in 0..destination.width as usize {
            let gx = (destination.x as i128 + x as i128) * UNIT;
            let coverage = overlap(gx, tx_grid, right_grid) * cy;
            if coverage == 0 {
                continue;
            }
            let sx = gx - tx_grid;
            let sy = gy - ty_grid;
            let ix = sx.div_euclid(UNIT);
            let iy = sy.div_euclid(UNIT);
            let fx = sx.rem_euclid(UNIT) as u128;
            let fy = sy.rem_euclid(UNIT) as u128;
            let unit = UNIT as u128;
            let clamp_x = |v: i128| v.clamp(0, (source_width - 1) as i128) as usize;
            let clamp_y = |v: i128| v.clamp(0, (source_height - 1) as i128) as usize;
            let indices = [
                (clamp_x(ix), clamp_y(iy)),
                (clamp_x(ix + 1), clamp_y(iy)),
                (clamp_x(ix), clamp_y(iy + 1)),
                (clamp_x(ix + 1), clamp_y(iy + 1)),
            ];
            let weights = [
                (unit - fx) * (unit - fy),
                fx * (unit - fy),
                (unit - fx) * fy,
                fx * fy,
            ];
            let offset = y * destination.stride + x * 4;
            for channel in 0..3 {
                let value = (0..4)
                    .map(|i| {
                        source[(indices[i].1 * source_width as usize + indices[i].0) * 4 + channel]
                            as u128
                            * weights[i]
                    })
                    .sum();
                output[offset + channel] = quantize(value);
            }
            output[offset + 3] = quantize(coverage * 255);
        }
    }
    check()?;
    Ok(())
}

/// A structurally checked unit sample, prepared before output admission.
pub(crate) struct UnitSample {
    source_width: u32,
    source_height: u32,
    destination: Rect,
    coordinates: (i128, i128, i128, i128),
    pub(crate) work: u64,
}
impl UnitSample {
    pub(crate) fn prepare(
        source_width: u32,
        source_height: u32,
        translation: [f64; 2],
        geometry: crate::raster_storage::RasterGeometry,
    ) -> Result<Self, String> {
        use crate::raster_storage::RasterFormat;
        if geometry.format != RasterFormat::Rgba8 {
            return Err("sampler destination must be RGBA".into());
        }
        let output = geometry.byte_len()?;
        if source_width == 0 || source_height == 0 {
            return Err("empty image or destination".into());
        }
        let source_len = checked_size(source_width, source_height, 4)?;
        let pixels = checked_size(geometry.width, geometry.height, 1)?;
        let work = pixels
            .checked_mul(4)
            .and_then(|v| v.checked_add(source_len.checked_mul(2)?))
            .and_then(|v| v.checked_add(output))
            .ok_or("work overflow")?;
        let conservative_bytes = source_len
            .checked_add(output.checked_mul(2).ok_or("byte overflow")?)
            .ok_or("byte overflow")?;
        if conservative_bytes > BYTE_LIMIT || work > WORK_LIMIT {
            return Err("invalid size or resource limit".into());
        }
        let destination = Rect {
            x: geometry.x,
            y: geometry.y,
            width: geometry.width,
            height: geometry.height,
            stride: geometry.stride as usize,
        };
        if !translation[0].is_finite() || !translation[1].is_finite() {
            return Err("unsupported image profile or transform".into());
        }
        let coordinates = unit_coordinates(
            source_width,
            source_height,
            &destination,
            translation[0],
            translation[1],
        )?;
        Ok(Self {
            source_width,
            source_height,
            destination,
            coordinates,
            work: work as u64,
        })
    }
    pub(crate) fn render(
        &self,
        source: &[u8],
        output: &mut [u8],
        token: Option<&crate::CancellationToken>,
    ) -> Result<(), String> {
        let mut check = || {
            if token.is_some_and(crate::CancellationToken::is_cancelled) {
                Err("cancelled".into())
            } else {
                Ok(())
            }
        };
        render_unit(
            source,
            self.source_width,
            self.source_height,
            &self.destination,
            self.coordinates,
            output,
            &mut check,
        )
    }
}

/// Encoded-sRGB RGB is reconstructed straight, with clamped texel-center bilinear
/// interpolation. Coverage is independent and becomes alpha. Both use ties-even
/// quantization. The sampler leaves RGB untinted and unassociated with alpha.
pub fn diagnostic_image_sample(metadata: &[u8], source: &[u8]) -> Result<Vec<u8>, String> {
    diagnostic_image_sample_cancellable(metadata, source, None)
}

/// Borrowed inputs remain live for the synchronous call. The sampler keeps no cache.
/// The reservation limits only this call's bytes.
pub fn diagnostic_image_sample_cancellable(
    metadata: &[u8],
    source: &[u8],
    token: Option<&crate::CancellationToken>,
) -> Result<Vec<u8>, String> {
    sample_with_hook(metadata, source, token, || {})
}

fn sample_with_hook(
    metadata: &[u8],
    source: &[u8],
    token: Option<&crate::CancellationToken>,
    mut hook: impl FnMut(),
) -> Result<Vec<u8>, String> {
    let mut check = || {
        hook();
        if token.is_some_and(|t| t.is_cancelled()) {
            Err("cancelled".to_string())
        } else {
            Ok(())
        }
    };
    check()?;
    if metadata.len() > 16_384 {
        return Err("descriptor too large".into());
    }
    let d: Descriptor = serde_json::from_slice(metadata).map_err(|e| e.to_string())?;
    let [a, b, c, e, tx, ty] = d.transform;
    if [a, b, c, e] != [1.0, 0.0, 0.0, 1.0]
        || d.opacity != 1.0
        || !tx.is_finite()
        || !ty.is_finite()
        || d.color_space != "srgb-encoded"
        || d.alpha != "opaque"
    {
        return Err("unsupported image profile or transform".into());
    }
    if d.source_width == 0
        || d.source_height == 0
        || d.destination.width == 0
        || d.destination.height == 0
    {
        return Err("empty image or destination".into());
    }
    let source_len = checked_size(d.source_width, d.source_height, 4)?;
    let row = (d.destination.width as usize)
        .checked_mul(4)
        .ok_or("row overflow")?;
    let output_len = d
        .destination
        .stride
        .checked_mul(d.destination.height as usize)
        .ok_or("output overflow")?;
    let pixels = checked_size(d.destination.width, d.destination.height, 1)?;
    // Conservative units charge descriptor parsing, hash and opacity scans,
    // output initialization and four texel reads per destination pixel.
    let work = pixels
        .checked_mul(4)
        .and_then(|v| v.checked_add(source_len.checked_mul(2)?))
        .and_then(|v| v.checked_add(output_len))
        .and_then(|v| v.checked_add(metadata.len()))
        .ok_or("work overflow")?;
    // Reserve a second output for the Python bytes copy (also conservative for Wasm).
    let bytes = (source_len as u64)
        .checked_add(metadata.len() as u64)
        .and_then(|v| v.checked_add((output_len as u64).checked_mul(2)?))
        .and_then(|v| v.checked_add(d.limits.parent_bytes))
        .ok_or("byte overflow")?;
    if source.len() != source_len
        || d.destination.stride < row
        || bytes > d.limits.max_bytes
        || bytes > BYTE_LIMIT as u64
        || work as u64 > d.limits.max_work
        || work > WORK_LIMIT
    {
        return Err("invalid size or resource limit".into());
    }
    let (tx_grid, ty_grid, right_grid, bottom_grid) =
        unit_coordinates(d.source_width, d.source_height, &d.destination, tx, ty)?;
    if d.source_sha256.len() != 64
        || !d
            .source_sha256
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
        || crate::digest(source) != d.source_sha256
    {
        return Err("source digest mismatch".into());
    }
    if source.chunks_exact(4).any(|p| p[3] != 255) {
        return Err("source must be opaque".into());
    }
    check()?;
    let mut output = Vec::new();
    output
        .try_reserve_exact(output_len)
        .map_err(|_| "output allocation failed")?;
    output.resize(output_len, 0);
    render_unit(
        source,
        d.source_width,
        d.source_height,
        &d.destination,
        (tx_grid, ty_grid, right_grid, bottom_grid),
        &mut output,
        &mut check,
    )?;
    Ok(output)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    fn descriptor(source: &[u8], x: i32, y: i32, w: u32, h: u32, tx: f64, ty: f64) -> Vec<u8> {
        serde_json::to_vec(&json!({"source_width":2,"source_height":2,"source_sha256":crate::digest(source),"color_space":"srgb-encoded","alpha":"opaque","transform":[1,0,0,1,tx,ty],"opacity":1,"destination":{"x":x,"y":y,"width":w,"height":h,"stride":w*4},"limits":{"max_bytes":10000,"max_work":10000}})).unwrap()
    }
    #[test]
    fn shifted_tiles_and_half_ties() {
        let src = [0, 0, 0, 255, 2, 0, 0, 255, 0, 2, 0, 255, 2, 2, 0, 255];
        let full =
            diagnostic_image_sample(&descriptor(&src, -1, -1, 4, 4, 0.5, 0.5), &src).unwrap();
        let tile = diagnostic_image_sample(&descriptor(&src, 0, 0, 2, 2, 0.5, 0.5), &src).unwrap();
        assert_eq!(&tile[..8], &full[20..28]);
        assert_eq!(&tile[8..], &full[36..44]);
        assert_eq!(&tile[..4], &[0, 0, 0, 64]);
        assert_eq!(&tile[12..], &[1, 1, 0, 255]);
        assert_eq!(quantize(AREA / 2), 0);
        assert_eq!(quantize(AREA + AREA / 2), 2);
        assert_eq!(quantize(2 * AREA + AREA / 2), 2);
    }
    #[test]
    fn exact_far_edge_and_grid_refusal() {
        let src = vec![255; 17 * 4];
        let mut d: serde_json::Value =
            serde_json::from_slice(&descriptor(&src, 17, 0, 1, 1, 0.5, 0.0)).unwrap();
        d["source_width"] = json!(17);
        d["source_height"] = json!(1);
        d["transform"][4] = json!(f64::from_bits(0.5_f64.to_bits() - 1));
        let out = diagnostic_image_sample(&serde_json::to_vec(&d).unwrap(), &src).unwrap();
        assert_eq!(out[3], 127);
        d["transform"][4] = json!(2_f64.powi(-60));
        assert!(diagnostic_image_sample(&serde_json::to_vec(&d).unwrap(), &src).is_err());
    }
    #[test]
    fn cancellation_before_work() {
        let src = [0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0, 255];
        let token = crate::CancellationToken::new();
        token.cancel();
        assert_eq!(
            diagnostic_image_sample_cancellable(
                &descriptor(&src, 0, 0, 2, 2, 0.0, 0.0),
                &src,
                Some(&token)
            ),
            Err("cancelled".into())
        );
    }
    #[test]
    fn cancellation_during_rows_and_before_return() {
        let src = [0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0, 255];
        let metadata = descriptor(&src, 0, 0, 2, 2, 0.0, 0.0);
        // Checks are before parsing, allocation, each row, and return.
        for cancel_on in [4, 5] {
            let token = crate::CancellationToken::new();
            let mut polls = 0;
            let result = sample_with_hook(&metadata, &src, Some(&token), || {
                polls += 1;
                if polls == cancel_on {
                    token.cancel();
                }
            });
            assert_eq!(result, Err("cancelled".into()));
            assert_eq!(polls, cancel_on);
        }
    }
    #[test]
    fn invalid_geometry_is_rejected_before_source_scans() {
        let src = [0, 0, 0, 0, 0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0, 255];
        let mut d: serde_json::Value =
            serde_json::from_slice(&descriptor(&src, 0, 0, 2, 2, 0.0, 0.0)).unwrap();
        d["transform"][4] = json!(2_f64.powi(-60));
        let phase_error = "translation finer than diagnostic grid";
        assert_eq!(
            diagnostic_image_sample(&serde_json::to_vec(&d).unwrap(), &src),
            Err(phase_error.into())
        );
        d["source_sha256"] = json!("0".repeat(64));
        assert_eq!(
            diagnostic_image_sample(&serde_json::to_vec(&d).unwrap(), &src),
            Err(phase_error.into())
        );
        d["transform"][4] = json!(f64::from_bits((COORD_LIMIT - 2.0).to_bits() + 1));
        assert_eq!(
            diagnostic_image_sample(&serde_json::to_vec(&d).unwrap(), &src),
            Err("coordinate outside diagnostic domain".into())
        );
    }
    #[test]
    fn wire_limits_are_target_width_independent() {
        let src = [0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0, 255];
        let metadata = descriptor(&src, 0, 0, 2, 2, 0.0, 0.0);
        let mut d: serde_json::Value = serde_json::from_slice(&metadata).unwrap();
        for limit in [1_u64 << 40, u64::MAX] {
            d["limits"]["max_bytes"] = json!(limit);
            d["limits"]["max_work"] = json!(limit);
            assert!(diagnostic_image_sample(&serde_json::to_vec(&d).unwrap(), &src).is_ok());
        }
        d["limits"]["parent_bytes"] = json!(BYTE_LIMIT as u64);
        assert!(diagnostic_image_sample(&serde_json::to_vec(&d).unwrap(), &src).is_err());
        d["limits"]["parent_bytes"] = json!(u64::MAX);
        assert!(diagnostic_image_sample(&serde_json::to_vec(&d).unwrap(), &src).is_err());
    }
    #[test]
    fn rejects_invalid_source_and_budget() {
        let mut src = [0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0, 255];
        let metadata = descriptor(&src, 0, 0, 2, 2, 0.0, 0.0);
        src[3] = 0;
        assert!(diagnostic_image_sample(&metadata, &src).is_err());
        let mut d: serde_json::Value = serde_json::from_slice(&metadata).unwrap();
        d["limits"]["max_work"] = json!(1);
        assert!(diagnostic_image_sample(&serde_json::to_vec(&d).unwrap(), &src).is_err());
    }
}
