//! Paint retained raw Alpha8 at integer offsets. Glyph provenance is outside this transport.
use crate::raster_storage::{OwnedAlphaSource, OwnedRaster, RasterFormat, RasterGeometry};
use crate::{CancellationToken, ResourceDomain};

fn cancelled(token: Option<&CancellationToken>) -> Result<(), String> {
    if token.is_some_and(CancellationToken::is_cancelled) {
        Err("cancelled".into())
    } else {
        Ok(())
    }
}

fn mul255_even(a: u8, b: u8) -> u8 {
    let n = u32::from(a) * u32::from(b);
    let q = n / 255;
    let r = n % 255;
    (q + u32::from(r * 2 > 255 || (r * 2 == 255 && q & 1 != 0))) as u8
}

pub fn preflight_alpha_paint(
    source: &OwnedAlphaSource,
    translation: [i32; 2],
    destination: RasterGeometry,
) -> Result<u64, String> {
    if destination.format != RasterFormat::Rgba8 {
        return Err("alpha paint destination must be rgba8".into());
    }
    let output = destination.byte_len()? as u64;
    let source_geometry = source.raster().geometry();
    if source_geometry.format != RasterFormat::Alpha8 {
        return Err("alpha source format".into());
    }
    for axis in 0..2 {
        let start = i64::from(translation[axis]);
        let extent = if axis == 0 {
            source_geometry.width
        } else {
            source_geometry.height
        };
        if start + i64::from(extent) > i64::from(i32::MAX) {
            return Err("alpha translation bounds overflow".into());
        }
    }
    output
        .checked_add(u64::from(destination.width) * u64::from(destination.height) * 4)
        .ok_or_else(|| "alpha paint work overflow".into())
}

pub fn paint_alpha(
    domain: &ResourceDomain,
    source: &OwnedAlphaSource,
    translation: [i32; 2],
    destination: RasterGeometry,
    paint: [u8; 4],
    token: Option<&CancellationToken>,
) -> Result<OwnedRaster, String> {
    preflight_alpha_paint(source, translation, destination)?;
    if !source.raster().belongs_to(domain) {
        return Err("alpha belongs to another resource domain".into());
    }
    let pixels = u64::from(destination.width) * u64::from(destination.height);
    let sg = source.raster().geometry();
    let input = source.raster().bytes();
    OwnedRaster::allocate(domain, destination, pixels * 4, token, |out| {
        for y in 0..destination.height {
            cancelled(token)?;
            let sy = i64::from(destination.y) + i64::from(y) - i64::from(translation[1]);
            if sy < 0 || sy >= i64::from(sg.height) {
                continue;
            }
            for x in 0..destination.width {
                if x & 8191 == 0 {
                    cancelled(token)?;
                }
                let sx = i64::from(destination.x) + i64::from(x) - i64::from(translation[0]);
                if sx < 0 || sx >= i64::from(sg.width) {
                    continue;
                }
                let a = input[sy as usize * sg.stride as usize + sx as usize];
                let alpha = mul255_even(a, paint[3]);
                if alpha == 0 {
                    continue;
                }
                let i = y as usize * destination.stride as usize + x as usize * 4;
                out[i..i + 3].copy_from_slice(&paint[..3]);
                out[i + 3] = alpha;
            }
        }
        Ok(())
    })
}
