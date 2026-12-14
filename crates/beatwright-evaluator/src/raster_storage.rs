//! Experimental owned raster storage outside the production image path.
use crate::resources::{SamplerLease, SamplerUse};
use crate::{CancellationToken, ResourceDomain};
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::sync::Arc;

const MAX_RASTER_BYTES: u64 = 64 * 1024 * 1024;

fn cancelled(token: Option<&CancellationToken>) -> Result<(), String> {
    if token.is_some_and(CancellationToken::is_cancelled) {
        Err("cancelled".into())
    } else {
        Ok(())
    }
}

/// Pixel layout for the owned storage.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum RasterFormat {
    Rgba8,
    Alpha8,
}

/// Global device origin and raster storage. Each full stride, including padding on
/// the last row, is owned and initialized. Only the unpadded bytes represent pixels.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct RasterGeometry {
    pub format: RasterFormat,
    pub x: i32,
    pub y: i32,
    pub width: u32,
    pub height: u32,
    pub stride: u32,
}
impl RasterGeometry {
    /// Validate using fixed-width arithmetic before conversion to the host size.
    pub fn byte_len(&self) -> Result<usize, String> {
        if self.width == 0 || self.height == 0 {
            return Err("empty raster geometry".into());
        }
        let channels = match self.format {
            RasterFormat::Rgba8 => 4,
            RasterFormat::Alpha8 => 1,
        };
        let row = u64::from(self.width)
            .checked_mul(channels)
            .ok_or("raster row overflow")?;
        if u64::from(self.stride) < row {
            return Err("raster stride too small".into());
        }
        let bytes = u64::from(self.stride)
            .checked_mul(u64::from(self.height))
            .filter(|n| *n <= MAX_RASTER_BYTES)
            .ok_or("raster size limit")?;
        // Bounds are kept representable in the fixed-width device coordinate space.
        i64::from(self.x)
            .checked_add(i64::from(self.width))
            .filter(|v| *v <= i64::from(i32::MAX))
            .ok_or("raster x bounds overflow")?;
        i64::from(self.y)
            .checked_add(i64::from(self.height))
            .filter(|v| *v <= i64::from(i32::MAX))
            .ok_or("raster y bounds overflow")?;
        usize::try_from(bytes).map_err(|_| "raster size does not fit host".into())
    }
}

struct RasterInner {
    geometry: RasterGeometry,
    bytes: Vec<u8>,
    _requested: SamplerLease,
    _excess: SamplerLease,
}

/// Immutable geometry and pixels share one retained domain reservation across clones.
#[derive(Clone)]
pub struct OwnedRaster(Arc<RasterInner>);
impl OwnedRaster {
    /// Reserve requested bytes, automatic initialization work, and additional fill work
    /// before allocation or fill. Callback-specific work remains caller-declared.
    /// The fill callback receives only the admitted slice. The domain excludes any
    /// unrelated allocations it makes and admits excess capacity before calling it.
    pub fn allocate(
        domain: &ResourceDomain,
        geometry: RasterGeometry,
        fill_work: u64,
        token: Option<&CancellationToken>,
        fill: impl FnOnce(&mut [u8]) -> Result<(), String>,
    ) -> Result<Self, String> {
        Self::allocate_with_hook(domain, geometry, fill_work, token, fill, || {})
    }

    fn allocate_with_hook(
        domain: &ResourceDomain,
        geometry: RasterGeometry,
        fill_work: u64,
        token: Option<&CancellationToken>,
        fill: impl FnOnce(&mut [u8]) -> Result<(), String>,
        before_publish: impl FnOnce(),
    ) -> Result<Self, String> {
        cancelled(token)?;
        let len = geometry.byte_len()?;
        let len64 = u64::try_from(len).map_err(|_| "raster size does not fit u64")?;
        let work = len64.checked_add(fill_work).ok_or("raster work overflow")?;
        let requested = domain.reserve_sampler(SamplerUse {
            bytes: len64,
            work: 0,
        })?;
        let _active = domain.reserve_sampler(SamplerUse { bytes: 0, work })?;
        cancelled(token)?;
        let mut bytes = Vec::new();
        bytes
            .try_reserve_exact(len)
            .map_err(|_| "raster allocation failed")?;
        let capacity = u64::try_from(bytes.capacity()).map_err(|_| "raster capacity overflow")?;
        let excess = domain.reserve_sampler(SamplerUse {
            bytes: capacity
                .checked_sub(len64)
                .ok_or("raster capacity below length")?,
            work: 0,
        })?;
        cancelled(token)?;
        bytes.resize(len, 0);
        fill(&mut bytes)?;
        cancelled(token)?;
        let raster = Self(Arc::new(RasterInner {
            geometry,
            bytes,
            _requested: requested,
            _excess: excess,
        }));
        before_publish();
        cancelled(token)?;
        Ok(raster)
    }

    pub fn geometry(&self) -> RasterGeometry {
        self.0.geometry
    }
    pub fn bytes(&self) -> &[u8] {
        &self.0.bytes
    }
    pub fn belongs_to(&self, domain: &ResourceDomain) -> bool {
        self.0._requested.belongs_to(domain)
    }

    /// A separately allocated transport copy retains its own charge in the same domain.
    pub fn transport_copy(
        &self,
        domain: &ResourceDomain,
        token: Option<&CancellationToken>,
    ) -> Result<Self, String> {
        if !self.belongs_to(domain) {
            return Err("raster belongs to another resource domain".into());
        }
        let work = u64::try_from(self.bytes().len()).map_err(|_| "copy work overflow")?;
        Self::allocate(domain, self.geometry(), work, token, |out| {
            out.copy_from_slice(self.bytes());
            Ok(())
        })
    }
}

/// Raw alpha transport identity. It covers only the bytes and dimensions.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct AlphaIdentity {
    pub profile: &'static str,
    pub width: u32,
    pub height: u32,
    pub sha256: String,
}

#[derive(Clone)]
pub struct OwnedAlphaSource {
    raster: OwnedRaster,
    identity: AlphaIdentity,
}
impl OwnedAlphaSource {
    pub fn ingest(
        domain: &ResourceDomain,
        width: u32,
        height: u32,
        bytes: &[u8],
        token: Option<&CancellationToken>,
    ) -> Result<Self, String> {
        let geometry = RasterGeometry {
            format: RasterFormat::Alpha8,
            x: 0,
            y: 0,
            width,
            height,
            stride: width,
        };
        if geometry.byte_len()? != bytes.len() {
            return Err("alpha byte length mismatch".into());
        }
        if bytes.len() > 4 * 1024 * 1024 {
            return Err("alpha pixel limit".into());
        }
        // Hashing the foreign buffer is charged as active work before allocation.
        let _hash_work = domain.reserve_sampler(SamplerUse {
            bytes: 0,
            work: bytes.len() as u64,
        })?;
        cancelled(token)?;
        let mut hasher = Sha256::new();
        for chunk in bytes.chunks(64 * 1024) {
            cancelled(token)?;
            hasher.update(chunk);
        }
        let sha256 = crate::digest_hex(&hasher.finalize());
        cancelled(token)?;
        let raster = OwnedRaster::allocate(domain, geometry, bytes.len() as u64, token, |out| {
            for (dst, src) in out.chunks_mut(64 * 1024).zip(bytes.chunks(64 * 1024)) {
                cancelled(token)?;
                dst.copy_from_slice(src);
            }
            Ok(())
        })?;
        Ok(Self {
            raster,
            identity: AlphaIdentity {
                profile: "raw-alpha8-v1",
                width,
                height,
                sha256,
            },
        })
    }
    pub fn raster(&self) -> &OwnedRaster {
        &self.raster
    }
    pub fn identity(&self) -> &AlphaIdentity {
        &self.identity
    }
}

/// A source identity is the SHA-256 of its tightly packed opaque RGBA pixels.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct RasterSourceIdentity(pub [u8; 32]);

/// Validated source and identity remain inseparable and share immutable storage.
#[derive(Clone)]
pub struct OwnedRasterSource {
    raster: OwnedRaster,
    identity: RasterSourceIdentity,
    png_identity: Option<Arc<crate::png_source::PngSourceIdentity>>,
}
impl OwnedRasterSource {
    /// Decode directly into admitted storage. `decode_work` accounts for decoder work.
    /// Initialization, digest and opacity validation add three units per byte.
    pub fn decode(
        domain: &ResourceDomain,
        width: u32,
        height: u32,
        identity: RasterSourceIdentity,
        decode_work: u64,
        token: Option<&CancellationToken>,
        decode: impl FnOnce(&mut [u8]) -> Result<(), String>,
    ) -> Result<Self, String> {
        Self::decode_inner(
            domain,
            width,
            height,
            Some(identity),
            decode_work,
            token,
            decode,
        )
    }

    /// Derive the identity from opaque pixels decoded directly into admitted storage.
    /// Decoder-private allocations remain outside the raster resource domain.
    pub fn decode_cold(
        domain: &ResourceDomain,
        width: u32,
        height: u32,
        decode_work: u64,
        token: Option<&CancellationToken>,
        decode: impl FnOnce(&mut [u8]) -> Result<(), String>,
    ) -> Result<Self, String> {
        Self::decode_inner(domain, width, height, None, decode_work, token, decode)
    }

    fn decode_inner(
        domain: &ResourceDomain,
        width: u32,
        height: u32,
        expected: Option<RasterSourceIdentity>,
        decode_work: u64,
        token: Option<&CancellationToken>,
        decode: impl FnOnce(&mut [u8]) -> Result<(), String>,
    ) -> Result<Self, String> {
        let stride = width.checked_mul(4).ok_or("source row overflow")?;
        let geometry = RasterGeometry {
            format: RasterFormat::Rgba8,
            x: 0,
            y: 0,
            width,
            height,
            stride,
        };
        let len = u64::try_from(geometry.byte_len()?).map_err(|_| "source size overflow")?;
        let work = len
            .checked_mul(2)
            .and_then(|v| v.checked_add(decode_work))
            .ok_or("source work overflow")?;
        let mut identity = None;
        let raster = OwnedRaster::allocate(domain, geometry, work, token, |bytes| {
            decode(bytes)?;
            cancelled(token)?;
            let mut hash = Sha256::new();
            for block in bytes.chunks(8192) {
                cancelled(token)?;
                hash.update(block);
            }
            let digest = RasterSourceIdentity(hash.finalize().into());
            if expected.is_some_and(|value| value != digest) {
                return Err("source digest mismatch".into());
            }
            for block in bytes.chunks(8192) {
                cancelled(token)?;
                if block.chunks_exact(4).any(|pixel| pixel[3] != 255) {
                    return Err("source must be opaque".into());
                }
            }
            identity = Some(digest);
            Ok(())
        })?;
        Ok(Self {
            raster,
            identity: identity.expect("successful fill derives identity"),
            png_identity: None,
        })
    }
    /// Sample the validated opaque source on the unit-scale device grid.
    /// Each call reserves its own output and sampling work in the source domain.
    pub fn sample_unit(
        &self,
        domain: &ResourceDomain,
        translation: [f64; 2],
        destination: RasterGeometry,
        token: Option<&CancellationToken>,
    ) -> Result<OwnedRaster, String> {
        cancelled(token)?;
        if !self.raster.belongs_to(domain) {
            return Err("source belongs to another resource domain".into());
        }
        let source_geometry = self.raster.geometry();
        let plan = crate::image_sampler::UnitSample::prepare(
            source_geometry.width,
            source_geometry.height,
            translation,
            destination,
        )?;
        let fill_work = plan
            .work
            .checked_sub(destination.byte_len()? as u64)
            .ok_or("sampler work underflow")?;
        OwnedRaster::allocate(domain, destination, fill_work, token, |output| {
            plan.render(self.raster.bytes(), output, token)
        })
    }

    /// Sample the validated opaque source on a fitted device grid.
    pub fn sample_fit(
        &self,
        domain: &ResourceDomain,
        grid: &crate::backing_grid::BackingGrid,
        translation: [f64; 2],
        destination: RasterGeometry,
        token: Option<&CancellationToken>,
    ) -> Result<OwnedRaster, String> {
        cancelled(token)?;
        if !self.raster.belongs_to(domain) {
            return Err("source belongs to another resource domain".into());
        }
        let source = self.raster.geometry();
        let plan = crate::fitted_image::FitSample::prepare(
            grid,
            [source.width, source.height],
            translation,
            destination,
        )?;
        let len = destination.byte_len()? as u64;
        let _scratch = domain.reserve_sampler(SamplerUse {
            bytes: crate::fitted_image::WIDE_POLICY_ALLOWANCE_BYTES,
            work: 0,
        })?;
        OwnedRaster::allocate(
            domain,
            destination,
            plan.work.checked_sub(len).ok_or("fit work underflow")?,
            token,
            |output| plan.render(self.raster.bytes(), output, token),
        )
    }

    pub fn raster(&self) -> &OwnedRaster {
        &self.raster
    }
    pub fn identity(&self) -> RasterSourceIdentity {
        self.identity
    }
    pub(crate) fn with_png_identity(
        mut self,
        identity: crate::png_source::PngSourceIdentity,
    ) -> Self {
        self.png_identity = Some(Arc::new(identity));
        self
    }
    /// Each source clone retained by a request carries its codec provenance.
    /// PNG provenance comes only from PNG decoding.
    pub fn png_identity(&self) -> Option<&crate::png_source::PngSourceIdentity> {
        self.png_identity.as_deref()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{ResourceLimitsV1, SamplerLimits};
    fn domain(bytes: u64, work: u64) -> ResourceDomain {
        ResourceDomain::with_sampler_limits(
            ResourceLimitsV1 {
                plans: 1,
                selections: 1,
                results: 1,
                active_calls: 1,
                plan_wire_bytes: 1,
            },
            SamplerLimits { bytes, work },
        )
        .unwrap()
    }
    fn geometry() -> RasterGeometry {
        RasterGeometry {
            format: RasterFormat::Rgba8,
            x: -1,
            y: 2,
            width: 1,
            height: 1,
            stride: 4,
        }
    }
    fn identity(bytes: &[u8]) -> RasterSourceIdentity {
        RasterSourceIdentity(Sha256::digest(bytes).into())
    }
    #[test]
    fn cancellation_after_metadata_allocation_releases_all_leases() {
        let d = domain(4, 100);
        let token = CancellationToken::new();
        let result = OwnedRaster::allocate_with_hook(
            &d,
            geometry(),
            7,
            Some(&token),
            |_| Ok(()),
            || token.cancel(),
        );
        assert!(matches!(result, Err(e) if e == "cancelled"));
        assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());
    }
    #[test]
    fn decode_is_admitted_before_callback_and_failures_release() {
        let d = domain(3, 100);
        let mut called = false;
        assert!(
            OwnedRasterSource::decode(&d, 1, 1, identity(&[1, 2, 3, 255]), 1, None, |_| {
                called = true;
                Ok(())
            })
            .is_err()
        );
        assert!(!called);
        let d = domain(4, 100);
        assert!(
            OwnedRasterSource::decode(&d, 1, 1, identity(&[1, 2, 3, 255]), 1, None, |_| Err(
                "decode failed".into()
            ))
            .is_err()
        );
        assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());
        assert!(
            OwnedRasterSource::decode(&d, 1, 1, identity(&[1, 2, 3, 0]), 4, None, |b| {
                b.copy_from_slice(&[1, 2, 3, 0]);
                Ok(())
            })
            .is_err()
        );
        assert!(
            OwnedRasterSource::decode(&d, 1, 1, identity(&[1, 2, 3, 255]), 4, None, |b| {
                b.fill(255);
                Ok(())
            })
            .is_err()
        );
        assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());
    }
    #[test]
    fn cancellation_after_decoder_releases_storage() {
        let d = domain(4, 100);
        let token = CancellationToken::default();
        let pixels = [1, 2, 3, 255];
        assert!(
            OwnedRasterSource::decode(&d, 1, 1, identity(&pixels), 4, Some(&token), |b| {
                b.copy_from_slice(&pixels);
                token.cancel();
                Ok(())
            })
            .is_err()
        );
        assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());
    }
    #[test]
    fn shared_and_transport_lifetimes_overlap_and_cross_domain_refuses() {
        let d = domain(8, 100);
        let other = domain(8, 100);
        let a = OwnedRaster::allocate(&d, geometry(), 4, None, |b| {
            b.fill(42);
            Ok(())
        })
        .unwrap();
        let shared = a.clone();
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 4);
        assert!(a.transport_copy(&other, None).is_err());
        let copy = a.transport_copy(&d, None).unwrap();
        assert_eq!(copy.geometry(), geometry());
        assert_eq!(copy.bytes(), &[42; 4]);
        assert!(a.transport_copy(&d, None).is_err());
        drop(a);
        drop(shared);
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 4);
        drop(copy);
        assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());
    }
    #[test]
    fn fixed_width_geometry_and_work_overflow_rejected() {
        assert!(RasterGeometry {
            width: u32::MAX,
            stride: u32::MAX,
            ..geometry()
        }
        .byte_len()
        .is_err());
        assert!(RasterGeometry {
            x: i32::MAX,
            ..geometry()
        }
        .byte_len()
        .is_err());
        assert!(RasterGeometry {
            height: u32::MAX,
            ..geometry()
        }
        .byte_len()
        .is_err());
        let d = domain(100, u64::MAX);
        assert!(
            OwnedRasterSource::decode(&d, 1, 1, identity(&[0; 4]), u64::MAX, None, |_| Ok(()))
                .is_err()
        );
        assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());
    }
    #[test]
    fn decoder_work_is_reserved_and_source_clones_retain_lease() {
        let pixels = [5, 6, 7, 255];
        let narrow = domain(4, 15);
        let mut called = false;
        assert!(
            OwnedRasterSource::decode(&narrow, 1, 1, identity(&pixels), 4, None, |_| {
                called = true;
                Ok(())
            })
            .is_err()
        );
        assert!(!called);
        assert_eq!(narrow.sampler_snapshot().unwrap(), SamplerUse::default());
        let d = domain(4, 16);
        let source = OwnedRasterSource::decode(&d, 1, 1, identity(&pixels), 4, None, |out| {
            assert_eq!(
                d.sampler_snapshot().unwrap(),
                SamplerUse { bytes: 4, work: 16 }
            );
            out.copy_from_slice(&pixels);
            Ok(())
        })
        .unwrap();
        assert_eq!(source.identity(), identity(&pixels));
        let clone = source.clone();
        drop(source);
        assert_eq!(
            d.sampler_snapshot().unwrap(),
            SamplerUse { bytes: 4, work: 0 }
        );
        drop(clone);
        assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());
    }
    #[test]
    fn cold_decode_matches_expected_identity_and_admission_boundaries() {
        let pixels = [1, 2, 3, 255, 9, 8, 7, 255];
        for (bytes, work) in [(7, 31), (8, 30)] {
            let d = domain(bytes, work);
            let mut called = false;
            assert!(OwnedRasterSource::decode_cold(&d, 2, 1, 7, None, |_| {
                called = true;
                Ok(())
            })
            .is_err());
            assert!(!called);
            assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());
        }
        let d = domain(16, 31);
        let cold = OwnedRasterSource::decode_cold(&d, 2, 1, 7, None, |out| {
            assert_eq!(
                d.sampler_snapshot().unwrap(),
                SamplerUse { bytes: 8, work: 31 }
            );
            out.copy_from_slice(&pixels);
            Ok(())
        })
        .unwrap();
        let expected = OwnedRasterSource::decode(&d, 2, 1, identity(&pixels), 7, None, |out| {
            out.copy_from_slice(&pixels);
            Ok(())
        })
        .unwrap();
        assert_eq!(cold.identity(), expected.identity());
        assert_eq!(cold.raster().bytes(), expected.raster().bytes());
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 16);
        drop((cold, expected));
        assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());
    }

    #[test]
    fn cold_decode_failure_cancellation_and_overflow_release_admission() {
        let d = domain(8, u64::MAX);
        assert!(
            OwnedRasterSource::decode_cold(&d, 1, 1, 0, None, |_| Err("failed".into())).is_err()
        );
        assert!(OwnedRasterSource::decode_cold(&d, 1, 1, 0, None, |out| {
            out.copy_from_slice(&[1, 2, 3, 0]);
            Ok(())
        })
        .is_err());
        let token = CancellationToken::default();
        assert!(
            OwnedRasterSource::decode_cold(&d, 1, 1, 0, Some(&token), |out| {
                out.copy_from_slice(&[1, 2, 3, 255]);
                token.cancel();
                Ok(())
            })
            .is_err()
        );
        let mut called = false;
        assert!(
            OwnedRasterSource::decode_cold(&d, 1, 1, u64::MAX, None, |_| {
                called = true;
                Ok(())
            })
            .is_err()
        );
        assert!(
            OwnedRasterSource::decode_cold(&d, u32::MAX, 1, 0, None, |_| {
                called = true;
                Ok(())
            })
            .is_err()
        );
        assert!(!called);
        assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());
    }
    #[test]
    fn full_stride_padding_is_owned_and_copied() {
        let d = domain(24, 100);
        assert_eq!(
            RasterGeometry {
                format: RasterFormat::Alpha8,
                width: 2,
                stride: 2,
                ..geometry()
            }
            .byte_len()
            .unwrap(),
            2
        );
        assert!(RasterGeometry {
            format: RasterFormat::Rgba8,
            width: 2,
            stride: 2,
            ..geometry()
        }
        .byte_len()
        .is_err());
        let geometry = RasterGeometry {
            width: 1,
            height: 2,
            stride: 6,
            ..geometry()
        };
        let raster = OwnedRaster::allocate(&d, geometry, 12, None, |out| {
            assert_eq!(out.len(), 12);
            out.copy_from_slice(&[1, 2, 3, 4, 9, 9, 5, 6, 7, 8, 9, 9]);
            Ok(())
        })
        .unwrap();
        let copy = raster.transport_copy(&d, None).unwrap();
        assert_eq!(copy.bytes(), raster.bytes());
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 24);
    }
    #[test]
    fn transport_charges_padding_initialization_and_copy() {
        let geometry = RasterGeometry {
            width: 1,
            height: 2,
            stride: 6,
            ..geometry()
        };
        let narrow = domain(24, 23);
        let raster = OwnedRaster::allocate(&narrow, geometry, 0, None, |_| Ok(())).unwrap();
        assert!(raster.transport_copy(&narrow, None).is_err());
        assert_eq!(
            narrow.sampler_snapshot().unwrap(),
            SamplerUse { bytes: 12, work: 0 }
        );
        let enough = domain(24, 24);
        let raster = OwnedRaster::allocate(&enough, geometry, 0, None, |_| Ok(())).unwrap();
        let copy = raster.transport_copy(&enough, None).unwrap();
        assert_eq!(copy.bytes().len(), 12);
        assert_eq!(copy.bytes(), raster.bytes());
    }
    #[test]
    fn unit_sample_matches_diagnostic_tiles_and_rejects_unsupported() {
        let pixels = [0, 0, 0, 255, 2, 0, 0, 255, 0, 2, 0, 255, 2, 2, 0, 255];
        let d = domain(128, 1000);
        let source = OwnedRasterSource::decode(&d, 2, 2, identity(&pixels), 16, None, |out| {
            out.copy_from_slice(&pixels);
            Ok(())
        })
        .unwrap();
        let destination = RasterGeometry {
            format: RasterFormat::Rgba8,
            x: -1,
            y: -1,
            width: 4,
            height: 4,
            stride: 16,
        };
        let sampled = source
            .sample_unit(&d, [0.5, 0.5], destination, None)
            .unwrap();
        let metadata = serde_json::to_vec(&serde_json::json!({"source_width":2,"source_height":2,"source_sha256":crate::digest(&pixels),"color_space":"srgb-encoded","alpha":"opaque","transform":[1,0,0,1,0.5,0.5],"opacity":1,"destination":{"x":-1,"y":-1,"width":4,"height":4,"stride":16},"limits":{"max_bytes":10000,"max_work":10000}})).unwrap();
        assert_eq!(
            sampled.bytes(),
            crate::image_sampler::diagnostic_image_sample(&metadata, &pixels).unwrap()
        );
        assert!(source
            .sample_unit(&d, [2_f64.powi(-60), 0.0], destination, None)
            .is_err());
        assert!(source
            .sample_unit(
                &d,
                [0.0, 0.0],
                RasterGeometry {
                    format: RasterFormat::Alpha8,
                    ..destination
                },
                None
            )
            .is_err());
        assert!(source
            .sample_unit(&domain(128, 1000), [0.0, 0.0], destination, None)
            .is_err());
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 80);
    }
    #[test]
    fn unit_sample_admission_overlap_and_cancel_preserve_source() {
        let pixels = [1, 2, 3, 255];
        let d = domain(8, 16);
        let source = OwnedRasterSource::decode(&d, 1, 1, identity(&pixels), 4, None, |out| {
            out.copy_from_slice(&pixels);
            Ok(())
        })
        .unwrap();
        let frame = source
            .sample_unit(&d, [0.0, 0.0], geometry(), None)
            .unwrap();
        assert!(source
            .sample_unit(&d, [0.0, 0.0], geometry(), None)
            .is_err());
        let token = CancellationToken::default();
        token.cancel();
        assert!(source
            .sample_unit(&d, [0.0, 0.0], geometry(), Some(&token))
            .is_err());
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 8);
        drop(frame);
        assert!(source.sample_unit(&d, [0.0, 0.0], geometry(), None).is_ok());
    }
    #[test]
    fn automatic_initialization_and_declared_fill_work_are_admitted() {
        let g = RasterGeometry {
            width: 1,
            height: 2,
            stride: 6,
            ..geometry()
        };
        let narrow = domain(12, 11);
        let mut called = false;
        assert!(OwnedRaster::allocate(&narrow, g, 0, None, |_| {
            called = true;
            Ok(())
        })
        .is_err());
        assert!(!called);
        assert_eq!(narrow.sampler_snapshot().unwrap(), SamplerUse::default());
        let exact = domain(12, 24);
        let raster = OwnedRaster::allocate(&exact, g, 12, None, |out| {
            assert_eq!(
                exact.sampler_snapshot().unwrap(),
                SamplerUse {
                    bytes: 12,
                    work: 24
                }
            );
            assert_eq!(out, &[0; 12]);
            Ok(())
        })
        .unwrap();
        assert_eq!(
            exact.sampler_snapshot().unwrap(),
            SamplerUse { bytes: 12, work: 0 }
        );
        drop(raster);
        let overflow = domain(12, u64::MAX);
        assert!(
            OwnedRaster::allocate(&overflow, g, u64::MAX, None, |_| panic!(
                "overflow must precede callback"
            ))
            .is_err()
        );
        assert_eq!(overflow.sampler_snapshot().unwrap(), SamplerUse::default());
    }
}
