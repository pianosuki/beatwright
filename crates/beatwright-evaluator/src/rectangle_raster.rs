//! Bounded analytic rasterization of rectangles for the experimental device-grid bridge.
use crate::backing_grid::BackingGrid;
use crate::raster_storage::{OwnedRaster, RasterFormat, RasterGeometry};
use crate::resources::SamplerUse;
use crate::{CancellationToken, ResourceDomain};
use num_bigint::BigInt;
use num_rational::BigRational;
use num_traits::{One, ToPrimitive, Zero};
use sha2::{Digest, Sha256};

/// Explicit logical edges avoid rounding `x + width` in binary64 before mapping.
#[derive(Clone, Debug)]
pub struct RectangleRequest {
    pub grid: BackingGrid,
    pub logical_edges: [f64; 4],
    pub rgba: [u8; 4],
    pub destination: RasterGeometry,
}
/// Request, source identity, geometry and pixels remain owned together.
#[derive(Clone)]
pub struct RectangleRaster {
    request: RectangleRequest,
    identity: [u8; 32],
    raster: OwnedRaster,
}
impl RectangleRaster {
    pub fn request(&self) -> &RectangleRequest {
        &self.request
    }
    pub fn identity(&self) -> [u8; 32] {
        self.identity
    }
    pub fn raster(&self) -> &OwnedRaster {
        &self.raster
    }
}

fn coverage(lo: &BigRational, hi: &BigRational, pixel: i64) -> BigRational {
    let left = lo
        .max(&BigRational::from_integer(BigInt::from(pixel)))
        .clone();
    let right = hi
        .min(&BigRational::from_integer(BigInt::from(pixel + 1)))
        .clone();
    (right - left).max(BigRational::zero())
}
fn alpha(area: BigRational, alpha: u8) -> u8 {
    let value = area * BigInt::from(alpha);
    let n = value.numer();
    let d = value.denom();
    let q = n / d;
    let remainder = n % d;
    let twice = &remainder * 2;
    let odd = &q % 2 != BigInt::zero();
    (q + BigInt::from(u8::from(twice > *d || (twice == *d && odd))))
        .to_u8()
        .unwrap()
}

/// Cheap storage and cost validation precedes exact setup arithmetic.
fn rectangle_work(request: &RectangleRequest) -> Result<u64, String> {
    let g = request.destination;
    let len = g.byte_len()? as u64;
    if g.format != RasterFormat::Rgba8 {
        return Err("rectangle requires RGBA storage".into());
    }
    let count = u64::from(g.width) * u64::from(g.height);
    if count > 4096 {
        return Err("exact rectangle pixel limit".into());
    }
    Ok(4096 + count * 4096 + len)
}

/// Validate exact geometry without allocating its output plane.
fn validate_rectangle(request: &RectangleRequest) -> Result<(u64, [BigRational; 4]), String> {
    let work = rectangle_work(request)?;
    let [left, top, right, bottom] = request.logical_edges;
    let [left, top] = request.grid.map_point([left, top])?;
    let [right, bottom] = request.grid.map_point([right, bottom])?;
    if left >= right || top >= bottom {
        return Err("rectangle edges must increase".into());
    }
    Ok((work, [left, top, right, bottom]))
}
pub(crate) fn preflight_rectangle(request: &RectangleRequest) -> Result<u64, String> {
    Ok(validate_rectangle(request)?.0)
}

pub fn rasterize_rectangle(
    domain: &ResourceDomain,
    request: RectangleRequest,
    token: Option<&CancellationToken>,
) -> Result<RectangleRaster, String> {
    if token.is_some_and(CancellationToken::is_cancelled) {
        return Err("cancelled".into());
    }
    let g = request.destination;
    let work = rectangle_work(&request)?;
    // Initialization is admitted by OwnedRaster itself.
    let _active = domain.reserve_sampler(SamplerUse {
        bytes: 0,
        work: work
            .checked_sub(g.byte_len()? as u64)
            .ok_or("rectangle work underflow")?,
    })?;
    // Exact mapping is setup work and must run inside the reservation.
    let (_, [left, top, right, bottom]) = validate_rectangle(&request)?;
    let mut identity = Sha256::new();
    identity.update(b"beatwright.analytic_rectangle_v1\0");
    for v in request
        .grid
        .logical()
        .into_iter()
        .chain(request.grid.backing())
    {
        identity.update(v.to_le_bytes());
    }
    for v in request.logical_edges {
        identity.update(v.to_bits().to_le_bytes());
    }
    identity.update(request.rgba);
    for v in [g.x as u32, g.y as u32, g.width, g.height, g.stride] {
        identity.update(v.to_le_bytes());
    }
    let identity = identity.finalize().into();
    let raster = OwnedRaster::allocate(domain, g, 0, token, |bytes| {
        let zero = BigRational::zero();
        let one = BigRational::one();
        // Clip to the logical canvas in the actual backing grid, including
        // fractional letterboxes. Pixels outside the scene remain transparent.
        let [canvas_left, canvas_top] = request.grid.map_point([0.0, 0.0])?;
        let [canvas_right, canvas_bottom] = request
            .grid
            .map_point(request.grid.logical().map(f64::from))?;
        let l = left.max(canvas_left).max(zero.clone());
        let t = top.max(canvas_top).max(zero.clone());
        let r = right
            .min(canvas_right)
            .min(BigRational::from_integer(request.grid.backing()[0].into()));
        let b = bottom
            .min(canvas_bottom)
            .min(BigRational::from_integer(request.grid.backing()[1].into()));
        for row in 0..g.height {
            if token.is_some_and(CancellationToken::is_cancelled) {
                return Err("cancelled".into());
            }
            let cy = coverage(&t, &b, i64::from(g.y) + i64::from(row));
            for col in 0..g.width {
                let cx = coverage(&l, &r, i64::from(g.x) + i64::from(col));
                let a = alpha((cx * &cy).min(one.clone()), request.rgba[3]);
                let offset = row as usize * g.stride as usize + col as usize * 4;
                // Transparent storage is canonical black, distinct from raw
                // sampler hidden RGB. The byte alpha is quantized once per shape.
                if a != 0 {
                    bytes[offset..offset + 4].copy_from_slice(&[
                        request.rgba[0],
                        request.rgba[1],
                        request.rgba[2],
                        a,
                    ]);
                }
            }
        }
        Ok(())
    })?;
    Ok(RectangleRaster {
        request,
        identity,
        raster,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{ResourceLimitsV1, SamplerLimits, SamplerUse};
    fn domain() -> ResourceDomain {
        ResourceDomain::with_sampler_limits(
            ResourceLimitsV1 {
                plans: 1,
                selections: 1,
                results: 1,
                active_calls: 1,
                plan_wire_bytes: 1,
            },
            SamplerLimits {
                bytes: 100000,
                work: 16 * 1024 * 1024,
            },
        )
        .unwrap()
    }
    fn request() -> RectangleRequest {
        RectangleRequest {
            grid: BackingGrid::new([2, 2], [2, 2], [2.0, 2.0], 1.0).unwrap(),
            logical_edges: [0.5, 0.5, 1.5, 1.5],
            rgba: [10, 20, 30, 255],
            destination: RasterGeometry {
                x: 0,
                y: 0,
                width: 2,
                height: 2,
                stride: 12,
                format: RasterFormat::Rgba8,
            },
        }
    }
    #[test]
    fn exact_setup_is_not_entered_without_work_admission() {
        let d = ResourceDomain::with_sampler_limits(
            ResourceLimitsV1 {
                plans: 1,
                selections: 1,
                results: 1,
                active_calls: 1,
                plan_wire_bytes: 1,
            },
            SamplerLimits {
                bytes: 1024,
                work: 1,
            },
        )
        .unwrap();
        let mut req = request();
        req.logical_edges[0] = f64::NAN;
        assert!(
            matches!(rasterize_rectangle(&d, req, None), Err(e) if e == "sampler resource domain limit: work")
        );
        assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());
    }
    #[test]
    fn fractional_coverage_and_padding_are_source_linked() {
        let d = domain();
        let result = rasterize_rectangle(&d, request(), None).unwrap();
        assert_eq!(
            result.raster().bytes(),
            &[
                10, 20, 30, 64, 10, 20, 30, 64, 0, 0, 0, 0, 10, 20, 30, 64, 10, 20, 30, 64, 0, 0,
                0, 0
            ]
        );
        assert_eq!(result.request().logical_edges, [0.5, 0.5, 1.5, 1.5]);
        let mut changed = request();
        changed.rgba[0] = 11;
        let other = rasterize_rectangle(&d, changed, None).unwrap();
        assert_ne!(result.identity(), other.identity());
        assert_eq!(d.sampler_snapshot().unwrap().work, 0);
    }
    #[test]
    fn exact_fit_clips_scene_and_never_rounds_letterbox() {
        let d = domain();
        let mut req = request();
        req.grid = BackingGrid::new([3, 2], [5, 5], [3.0, 3.0], 1.5).unwrap();
        req.logical_edges = [-1.0, -1.0, 4.0, 3.0];
        req.destination = RasterGeometry {
            x: 0,
            y: 0,
            width: 5,
            height: 5,
            stride: 20,
            format: RasterFormat::Rgba8,
        };
        let result = rasterize_rectangle(&d, req, None).unwrap();
        let alpha: Vec<_> = result
            .raster()
            .bytes()
            .chunks_exact(4)
            .map(|p| p[3])
            .collect();
        assert_eq!(alpha, [vec![42; 5], vec![255; 15], vec![42; 5]].concat());
    }
    #[test]
    fn tiny_edge_ties_even_and_failure_cleanup() {
        let d = domain();
        let mut req = request();
        req.rgba[3] = 2;
        let result = rasterize_rectangle(&d, req, None).unwrap();
        assert!(result.raster().bytes().iter().all(|&v| v == 0)); // 2 * 1/4 = 0.5 -> even 0
        drop(result);
        assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());
        let mut req = request();
        req.logical_edges[0] = f64::NAN;
        assert!(rasterize_rectangle(&d, req, None).is_err());
        let mut req = request();
        req.destination.width = 4097;
        req.destination.stride = 4097 * 4;
        assert!(rasterize_rectangle(&d, req, None).is_err());
        let token = CancellationToken::default();
        token.cancel();
        assert!(rasterize_rectangle(&d, request(), Some(&token)).is_err());
        assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());
    }

    #[test]
    fn padded_initialization_work_is_admitted_before_allocation() {
        let d = ResourceDomain::with_sampler_limits(
            ResourceLimitsV1 {
                plans: 1,
                selections: 1,
                results: 1,
                active_calls: 1,
                plan_wire_bytes: 1,
            },
            SamplerLimits {
                bytes: 100000,
                work: 4096 + 4096 + 65535,
            },
        )
        .unwrap();
        let mut req = request();
        req.destination.width = 1;
        req.destination.height = 1;
        req.destination.stride = 65536;
        assert!(
            matches!(rasterize_rectangle(&d, req, None), Err(e) if e == "sampler resource domain limit: work")
        );
        assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());
    }
    #[test]
    fn rectangle_work_counts_output_initialization_once() {
        let mut req = request();
        req.destination.width = 1;
        req.destination.height = 1;
        req.destination.stride = 8;
        let d = ResourceDomain::with_sampler_limits(
            ResourceLimitsV1 {
                plans: 1,
                selections: 1,
                results: 1,
                active_calls: 1,
                plan_wire_bytes: 1,
            },
            SamplerLimits {
                bytes: 8,
                work: 4096 + 4096 + 8,
            },
        )
        .unwrap();
        assert!(rasterize_rectangle(&d, req, None).is_ok());
    }
}
