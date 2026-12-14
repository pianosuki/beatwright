//! Private decoder for a subset of PNG sources. Rendering happens outside this module.
use crate::raster_storage::OwnedRasterSource;
use crate::resources::SamplerUse;
use crate::{CancellationToken, ResourceDomain};
use miniz_oxide::{
    inflate::stream::{inflate, InflateState},
    DataFormat, MZFlush, MZStatus,
};
use serde::Serialize;
use sha2::{Digest, Sha256};

pub const MAX_PNG_BYTES: usize = 16 * 1024 * 1024;
const PROFILE: &str = "png-rgb8-rgba8-opaque-unmanaged-v1";
const BACKEND: &str = "miniz_oxide-0.8.9-beatwright.1-v1";
const CHUNK: usize = 8192;

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct PngSourceIdentity {
    pub encoded_sha256: String,
    pub rgba_sha256: String,
    pub width: u32,
    pub height: u32,
    pub profile: &'static str,
    pub backend: &'static str,
}
#[derive(Clone)]
pub struct PngSource {
    source: OwnedRasterSource,
}
fn check(token: Option<&CancellationToken>) -> Result<(), String> {
    if token.is_some_and(CancellationToken::is_cancelled) {
        Err("cancelled".into())
    } else {
        Ok(())
    }
}
fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}
fn be(bytes: &[u8]) -> u32 {
    u32::from_be_bytes(bytes.try_into().unwrap())
}
fn crc(data: &[u8], token: Option<&CancellationToken>) -> Result<u32, String> {
    let mut c = !0u32;
    for block in data.chunks(CHUNK) {
        check(token)?;
        for &b in block {
            c ^= u32::from(b);
            for _ in 0..8 {
                c = (c >> 1) ^ (0xedb88320 & (0u32.wrapping_sub(c & 1)));
            }
        }
    }
    Ok(!c)
}
// Fields drop in declaration order. This frees the allocation before either
// domain credit returns, including on errors and cancellation.
struct AdmittedBuffer {
    bytes: Vec<u8>,
    _requested: crate::resources::SamplerLease,
    _excess: crate::resources::SamplerLease,
}
impl std::ops::Deref for AdmittedBuffer {
    type Target = Vec<u8>;
    fn deref(&self) -> &Self::Target {
        &self.bytes
    }
}
impl std::ops::DerefMut for AdmittedBuffer {
    fn deref_mut(&mut self) -> &mut Self::Target {
        &mut self.bytes
    }
}
fn reserve_vec(domain: &ResourceDomain, len: usize) -> Result<AdmittedBuffer, String> {
    let requested = domain.reserve_sampler(SamplerUse {
        bytes: len as u64,
        work: 0,
    })?;
    let mut bytes = Vec::new();
    bytes
        .try_reserve_exact(len)
        .map_err(|_| "PNG allocation failed")?;
    let excess = domain.reserve_sampler(SamplerUse {
        bytes: (bytes.capacity() - len) as u64,
        work: 0,
    })?;
    Ok(AdmittedBuffer {
        bytes,
        _requested: requested,
        _excess: excess,
    })
}

impl PngSource {
    /// Copy input under a domain lease and derive the identity from the copy and
    /// the decoded raster. Discard the encoded bytes on return.
    pub fn decode(
        domain: &ResourceDomain,
        input: &[u8],
        token: Option<&CancellationToken>,
    ) -> Result<Self, String> {
        check(token)?;
        if input.len() > MAX_PNG_BYTES || input.len() < 8 {
            return Err("PNG encoded size limit or truncated signature".into());
        }
        let mut encoded = reserve_vec(domain, input.len())?;
        let _work = domain.reserve_sampler(SamplerUse {
            bytes: 0,
            work: (input.len() as u64)
                .checked_mul(12)
                .ok_or("PNG work overflow")?,
        })?;
        let mut hash = Sha256::new();
        for part in input.chunks(CHUNK) {
            check(token)?;
            encoded.extend_from_slice(part);
            hash.update(part);
        }
        let encoded_sha256 = hex(&hash.finalize());
        if &encoded[..8] != b"\x89PNG\r\n\x1a\n" {
            return Err("invalid PNG signature".into());
        }
        let mut pos = 8usize;
        let mut width = 0;
        let mut height = 0;
        let mut channels = 0usize;
        let mut phase = 0u8;
        let mut idat_start = 0usize;
        let mut idat_end = 0usize;
        while pos < encoded.len() {
            check(token)?;
            let header = encoded
                .get(pos..pos.checked_add(8).ok_or("PNG chunk overflow")?)
                .ok_or("truncated PNG chunk")?;
            let len = be(&header[..4]) as usize;
            let end = pos
                .checked_add(12)
                .and_then(|v| v.checked_add(len))
                .ok_or("PNG chunk overflow")?;
            let chunk = encoded.get(pos..end).ok_or("truncated PNG chunk")?;
            if crc(&chunk[4..8 + len], token)? != be(&chunk[8 + len..]) {
                return Err("PNG chunk CRC mismatch".into());
            }
            match &chunk[4..8] {
                b"IHDR" if phase == 0 && len == 13 => {
                    width = be(&chunk[8..12]);
                    height = be(&chunk[12..16]);
                    channels = match chunk[17] {
                        2 => 3,
                        6 => 4,
                        _ => return Err("unsupported PNG color type".into()),
                    };
                    if width == 0 || height == 0 || chunk[16] != 8 || chunk[18..21] != [0, 0, 0] {
                        return Err("unsupported PNG dimensions or format".into());
                    }
                    if width > 16384
                        || height > 16384
                        || u64::from(width) * u64::from(height) > 4 * 1024 * 1024
                    {
                        return Err("PNG dimensions limit".into());
                    }
                    crate::raster_storage::RasterGeometry {
                        format: crate::raster_storage::RasterFormat::Rgba8,
                        x: 0,
                        y: 0,
                        width,
                        height,
                        stride: width.checked_mul(4).ok_or("PNG row overflow")?,
                    }
                    .byte_len()?;
                    phase = 1;
                }
                b"IDAT" if phase == 1 || phase == 2 => {
                    if phase == 1 {
                        idat_start = pos;
                    }
                    phase = 2;
                    idat_end = end;
                }
                b"IEND" if phase == 2 && len == 0 && end == encoded.len() => {
                    phase = 3;
                }
                _ => return Err("unsupported PNG chunk or order".into()),
            }
            pos = end;
        }
        if phase != 3 {
            return Err("incomplete PNG".into());
        }
        let row = (width as usize)
            .checked_mul(channels)
            .ok_or("PNG row overflow")?;
        let scan = row.checked_add(1).ok_or("PNG row overflow")?;
        let scratch_len = scan.checked_mul(2).ok_or("PNG scratch overflow")?;
        let mut scratch = reserve_vec(domain, scratch_len)?;
        let _state = domain.reserve_sampler(SamplerUse {
            bytes: std::mem::size_of::<InflateState>() as u64,
            work: 0,
        })?;
        let filtered_len = scan
            .checked_mul(height as usize)
            .ok_or("PNG size overflow")?;
        let _inflate_work = domain.reserve_sampler(SamplerUse {
            bytes: 0,
            work: (filtered_len as u64)
                .checked_mul(4)
                .ok_or("PNG work overflow")?,
        })?;
        check(token)?;
        scratch.resize(scratch_len, 0);
        let mut state = InflateState::new(DataFormat::Zlib);
        let source = OwnedRasterSource::decode_cold(
            domain,
            width,
            height,
            (filtered_len as u64)
                .checked_mul(4)
                .ok_or("PNG work overflow")?,
            token,
            |out| {
                let mut chunk_pos = idat_start;
                let mut at = chunk_pos + 8;
                let mut end = at + be(&encoded[chunk_pos..chunk_pos + 4]) as usize;
                let mut filled = 0usize;
                let mut y = 0usize;
                let mut current = 0usize;
                let mut ended = false;
                loop {
                    check(token)?;
                    while at == end && chunk_pos < idat_end {
                        check(token)?;
                        chunk_pos = end + 4;
                        if chunk_pos < idat_end {
                            at = chunk_pos + 8;
                            end = at + be(&encoded[chunk_pos..chunk_pos + 4]) as usize;
                        }
                    }
                    if ended {
                        if chunk_pos < idat_end {
                            return Err("trailing PNG compressed data".into());
                        }
                        break;
                    }
                    let input_end = if chunk_pos < idat_end {
                        (at + CHUNK).min(end)
                    } else {
                        at
                    };
                    let input = if chunk_pos < idat_end {
                        &encoded[at..input_end]
                    } else {
                        &[]
                    };
                    let output = if y == height as usize {
                        &mut scratch[current..current + 1]
                    } else {
                        &mut scratch[current + filled..current + scan]
                    };
                    let result = inflate(&mut state, input, output, MZFlush::None);
                    at += result.bytes_consumed;
                    if y == height as usize && result.bytes_written != 0 {
                        return Err("excess PNG decoded data".into());
                    }
                    filled += result.bytes_written;
                    match result.status {
                        Ok(MZStatus::StreamEnd) => ended = true,
                        Ok(_) => {}
                        Err(_) => return Err("invalid or truncated PNG zlib stream".into()),
                    }
                    if filled == scan && y < height as usize {
                        let filter = scratch[current];
                        if filter > 4 {
                            return Err("invalid PNG filter".into());
                        }
                        let previous = if current == 0 { scan } else { 0 };
                        for x in 0..row {
                            if x % CHUNK == 0 {
                                check(token)?;
                            }
                            let i = current + 1 + x;
                            let a = if x >= channels {
                                scratch[i - channels]
                            } else {
                                0
                            };
                            let b = if y > 0 { scratch[previous + 1 + x] } else { 0 };
                            let c = if y > 0 && x >= channels {
                                scratch[previous + 1 + x - channels]
                            } else {
                                0
                            };
                            let predictor = match filter {
                                0 => 0,
                                1 => a,
                                2 => b,
                                3 => ((u16::from(a) + u16::from(b)) / 2) as u8,
                                _ => {
                                    let p = i32::from(a) + i32::from(b) - i32::from(c);
                                    let (pa, pb, pc) = (
                                        (p - i32::from(a)).abs(),
                                        (p - i32::from(b)).abs(),
                                        (p - i32::from(c)).abs(),
                                    );
                                    if pa <= pb && pa <= pc {
                                        a
                                    } else if pb <= pc {
                                        b
                                    } else {
                                        c
                                    }
                                }
                            };
                            scratch[i] = scratch[i].wrapping_add(predictor);
                        }
                        for x in 0..width as usize {
                            if x % CHUNK == 0 {
                                check(token)?;
                            }
                            let i = current + 1 + x * channels;
                            let o = (y * width as usize + x) * 4;
                            out[o..o + 3].copy_from_slice(&scratch[i..i + 3]);
                            out[o + 3] = if channels == 4 { scratch[i + 3] } else { 255 };
                        }
                        current = previous;
                        filled = 0;
                        y += 1;
                    }
                    if result.bytes_consumed == 0 && result.bytes_written == 0 && !ended {
                        return Err("truncated or stalled PNG zlib stream".into());
                    }
                }
                if y != height as usize || filled != 0 {
                    return Err("truncated PNG pixels".into());
                }
                Ok(())
            },
        )?;
        let identity = PngSourceIdentity {
            encoded_sha256,
            rgba_sha256: hex(&source.identity().0),
            width,
            height,
            profile: PROFILE,
            backend: BACKEND,
        };
        check(token)?;
        Ok(Self {
            source: source.with_png_identity(identity),
        })
    }
    pub fn identity(&self) -> &PngSourceIdentity {
        self.source.png_identity().expect("PNG source has identity")
    }
    pub fn source(&self) -> OwnedRasterSource {
        self.source.clone()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{resources::SamplerLimits, ResourceLimitsV1};
    fn domain(bytes: u64) -> ResourceDomain {
        ResourceDomain::with_sampler_limits(
            ResourceLimitsV1 {
                plans: 1,
                selections: 1,
                results: 1,
                active_calls: 1,
                plan_wire_bytes: 1,
            },
            SamplerLimits {
                bytes,
                work: 1_000_000,
            },
        )
        .unwrap()
    }
    const RGB: &[u8] = &[
        137, 80, 78, 71, 13, 10, 26, 10, 0, 0, 0, 13, 73, 72, 68, 82, 0, 0, 0, 2, 0, 0, 0, 1, 8, 2,
        0, 0, 0, 123, 64, 232, 221, 0, 0, 0, 15, 73, 68, 65, 84, 120, 156, 99, 96, 100, 98, 102,
        97, 101, 3, 0, 0, 63, 0, 22, 33, 186, 212, 84, 0, 0, 0, 0, 73, 69, 78, 68, 174, 66, 96,
        130,
    ];
    const ALPHA: &[u8] = &[
        137, 80, 78, 71, 13, 10, 26, 10, 0, 0, 0, 13, 73, 72, 68, 82, 0, 0, 0, 1, 0, 0, 0, 1, 8, 6,
        0, 0, 0, 31, 21, 196, 137, 0, 0, 0, 13, 73, 68, 65, 84, 120, 156, 99, 96, 100, 98, 174, 7,
        0, 0, 148, 0, 134, 180, 21, 3, 27, 0, 0, 0, 0, 73, 69, 78, 68, 174, 66, 96, 130,
    ];
    #[test]
    fn decodes_and_releases_scratch() {
        let d = domain(1_000_000);
        let s = PngSource::decode(&d, RGB, None).unwrap();
        assert_eq!(s.source().raster().bytes(), &[1, 2, 3, 255, 4, 5, 6, 255]);
        assert_eq!((s.identity().width, s.identity().height), (2, 1));
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 8);
        drop(s);
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 0);
    }
    #[test]
    fn rejects_transparency_corruption_and_capacity() {
        let d = domain(1_000_000);
        assert!(PngSource::decode(&d, ALPHA, None).is_err());
        let mut bad = RGB.to_vec();
        bad[30] ^= 1;
        assert!(PngSource::decode(&d, &bad, None).is_err());
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 0);
        assert!(PngSource::decode(&domain(10), RGB, None).is_err());
    }
    #[test]
    fn all_filters_and_split_idat() {
        let d = domain(1_000_000);
        let png: &[u8] = &[
            137, 80, 78, 71, 13, 10, 26, 10, 0, 0, 0, 13, 73, 72, 68, 82, 0, 0, 0, 2, 0, 0, 0, 5,
            8, 2, 0, 0, 0, 224, 209, 170, 203, 0, 0, 0, 2, 73, 68, 65, 84, 120, 156, 98, 164, 145,
            43, 0, 0, 0, 0, 73, 68, 65, 84, 53, 175, 6, 30, 0, 0, 0, 29, 73, 68, 65, 84, 99, 96,
            100, 98, 102, 97, 101, 3, 145, 204, 204, 204, 76, 140, 96, 0, 100, 177, 48, 49, 49,
            177, 64, 120, 0, 6, 21, 0, 78, 11, 85, 83, 178, 0, 0, 0, 0, 73, 69, 78, 68, 174, 66,
            96, 130,
        ];
        let source = PngSource::decode(&d, png, None).unwrap();
        assert_eq!(
            source.source().raster().bytes(),
            &[
                1, 2, 3, 255, 4, 5, 6, 255, 2, 3, 4, 255, 5, 6, 7, 255, 3, 4, 5, 255, 6, 7, 8, 255,
                4, 5, 6, 255, 7, 8, 9, 255, 5, 6, 7, 255, 8, 9, 10, 255
            ]
        );
    }

    #[test]
    fn rejects_extra_stream_metadata_and_cancel() {
        let d = domain(1_000_000);
        let mut trailing = RGB.to_vec();
        trailing.push(0);
        assert!(PngSource::decode(&d, &trailing, None).is_err());
        let mut metadata = RGB.to_vec();
        let mut chunk = Vec::new();
        chunk.extend_from_slice(&1u32.to_be_bytes());
        chunk.extend_from_slice(b"sRGB");
        chunk.push(0);
        let checksum = crc(&chunk[4..], None).unwrap();
        chunk.extend_from_slice(&checksum.to_be_bytes());
        metadata.splice(33..33, chunk);
        assert!(PngSource::decode(&d, &metadata, None).is_err());
        let token = CancellationToken::new();
        token.cancel();
        assert_eq!(
            PngSource::decode(&d, RGB, Some(&token)).err().as_deref(),
            Some("cancelled")
        );
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 0);
    }
    #[test]
    fn exact_simultaneous_byte_and_work_admission() {
        let encoded = RGB.len() as u64;
        let filtered = 7u64;
        let rgba = 8u64;
        let bytes = encoded + 2 * filtered + std::mem::size_of::<InflateState>() as u64 + rgba;
        let work = 12 * encoded + 8 * filtered + 3 * rgba;
        let make = |bytes, work| {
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
        };
        let insufficient_bytes = make(bytes - 1, work);
        assert!(PngSource::decode(&insufficient_bytes, RGB, None).is_err());
        assert_eq!(
            insufficient_bytes.sampler_snapshot().unwrap(),
            SamplerUse::default()
        );
        let insufficient_work = make(bytes, work - 1);
        assert!(PngSource::decode(&insufficient_work, RGB, None).is_err());
        assert_eq!(
            insufficient_work.sampler_snapshot().unwrap(),
            SamplerUse::default()
        );
        let exact = make(bytes, work);
        let source = PngSource::decode(&exact, RGB, None).unwrap();
        assert_eq!(exact.sampler_peak(), SamplerUse { bytes, work });
        assert_eq!(
            exact.sampler_snapshot().unwrap(),
            SamplerUse {
                bytes: rgba,
                work: 0
            }
        );
        drop(source);
        assert_eq!(exact.sampler_snapshot().unwrap(), SamplerUse::default());
    }

    #[test]
    fn equal_pixels_different_dimensions_remain_distinct() {
        let vertical: &[u8] = &[
            137, 80, 78, 71, 13, 10, 26, 10, 0, 0, 0, 13, 73, 72, 68, 82, 0, 0, 0, 1, 0, 0, 0, 2,
            8, 2, 0, 0, 0, 22, 227, 33, 112, 0, 0, 0, 16, 73, 68, 65, 84, 120, 156, 99, 96, 100,
            98, 102, 96, 97, 101, 3, 0, 0, 70, 0, 22, 119, 245, 200, 127, 0, 0, 0, 0, 73, 69, 78,
            68, 174, 66, 96, 130,
        ];
        let d = domain(1_000_000);
        let horizontal = PngSource::decode(&d, RGB, None).unwrap();
        let vertical = PngSource::decode(&d, vertical, None).unwrap();
        assert_eq!(
            horizontal.source().raster().bytes(),
            vertical.source().raster().bytes()
        );
        assert_eq!(
            horizontal.identity().rgba_sha256,
            vertical.identity().rgba_sha256
        );
        assert_ne!(horizontal.identity(), vertical.identity());
        assert_eq!(
            (horizontal.identity().width, horizontal.identity().height),
            (2, 1)
        );
        assert_eq!(
            (vertical.identity().width, vertical.identity().height),
            (1, 2)
        );
    }
}
