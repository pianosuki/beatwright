//! Bounded diagnostic adapter for one call, outside the production path.
use crate::device_grid_compositor::{self as grid, Content, Layer, Limits, Mask, Plane, Rect};
use crate::resources::SamplerLimits;
use crate::sampler_session::{
    SamplerSession, SamplerSource, SamplerStorageLease, SamplerWorkLease,
};
use crate::{CancellationToken, ResourceDomain, ResourceLimitsV1};
use serde::Deserialize;
use serde_json::{json, Value};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    source_width: u32,
    source_height: u32,
    source_sha256: String,
    bytes_limit: u64,
    work_limit: u64,
    operations: Vec<Operation>,
}
#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Operation {
    Sample {
        descriptor: Value,
        #[serde(default)]
        cancel: bool,
    },
    Hold,
    Release,
    Snapshot,
    Compose {
        x: i32,
        y: i32,
        width: u32,
        height: u32,
        solid: [u8; 4],
        image_first: bool,
        opacity: u8,
        mask: u8,
        #[serde(default)]
        clip: Option<[i32; 4]>,
        #[serde(default)]
        isolated: bool,
        #[serde(default)]
        cancel: bool,
    },
}
fn usage(domain: &ResourceDomain) -> Value {
    let s = domain
        .sampler_snapshot()
        .expect("configured sampler budget");
    json!({"bytes":s.bytes,"work":s.work})
}
/// The descriptor, source and returned JSON are transport-owned outside this call.
/// The adapter holds declared input and serialization reservations during the call.
/// The caller needs a separate transport lifetime policy for a retained response.
pub fn ordered_diagnostic(descriptor: &[u8], source: &[u8]) -> Result<Vec<u8>, String> {
    if descriptor.len() > 16_384 || source.len() > 65_536 {
        return Err("diagnostic input too large".into());
    }
    let request: Request = serde_json::from_slice(descriptor).map_err(|e| e.to_string())?;
    if request.operations.len() > 16 {
        return Err("too many operations".into());
    }
    let domain = ResourceDomain::with_sampler_limits(
        ResourceLimitsV1 {
            plans: 1,
            selections: 1,
            results: 1,
            active_calls: 1,
            plan_wire_bytes: 1,
        },
        SamplerLimits {
            bytes: request.bytes_limit,
            work: request.work_limit,
        },
    )?;
    let _input = SamplerStorageLease::reserve(
        &domain,
        descriptor
            .len()
            .checked_add(source.len())
            .ok_or("size overflow")? as u64,
    )?;
    let clone_lease = SamplerStorageLease::reserve(&domain, source.len() as u64)?;
    let mut owned_source = Vec::new();
    owned_source
        .try_reserve_exact(source.len())
        .map_err(|_| "source allocation failed")?;
    owned_source.extend_from_slice(source);
    let input = SamplerSource::new(
        &domain,
        request.source_width,
        request.source_height,
        owned_source,
        &request.source_sha256,
        None,
    )?;
    drop(clone_lease);
    let mut session = SamplerSession::new(domain.clone(), input)?;
    let mut held = None;
    let mut latest_rect: Option<(i32, i32, u32, u32, usize)> = None;
    let mut reports = Vec::new();
    let mut frame: Option<Vec<u8>> = None;
    let mut frame_lease = None;
    for op in request.operations {
        let result: Result<(), String> = match op {
            Operation::Sample { descriptor, cancel } => (|| {
                let d = descriptor
                    .get("destination")
                    .and_then(Value::as_object)
                    .ok_or("destination must be an object")?;
                let signed = |key: &str| -> Result<i32, String> {
                    d.get(key)
                        .and_then(Value::as_i64)
                        .and_then(|v| i32::try_from(v).ok())
                        .ok_or_else(|| format!("invalid destination {key}"))
                };
                let unsigned = |key: &str| -> Result<u64, String> {
                    d.get(key)
                        .and_then(Value::as_u64)
                        .ok_or_else(|| format!("invalid destination {key}"))
                };
                let width = u32::try_from(unsigned("width")?)
                    .map_err(|_| "invalid size or resource limit")?;
                let height = u32::try_from(unsigned("height")?)
                    .map_err(|_| "invalid size or resource limit")?;
                let stride = unsigned("stride")?;
                let row = u64::from(width)
                    .checked_mul(4)
                    .ok_or("invalid size or resource limit")?;
                let size = stride
                    .checked_mul(u64::from(height))
                    .ok_or("invalid size or resource limit")?;
                if width == 0 || height == 0 || stride < row || size > 64 * 1024 * 1024 {
                    return Err("invalid size or resource limit".into());
                }
                let rect = (
                    signed("x")?,
                    signed("y")?,
                    width,
                    height,
                    usize::try_from(stride).map_err(|_| "invalid size or resource limit")?,
                );
                let metadata = serde_json::to_vec(&descriptor).map_err(|e| e.to_string())?;
                let token = CancellationToken::new();
                if cancel {
                    token.cancel();
                }
                session.sample(&metadata, Some(&token))?;
                latest_rect = Some(rect);
                Ok(())
            })(),
            Operation::Hold => {
                held = session.latest();
                if held.is_some() {
                    Ok(())
                } else {
                    Err("no latest sample".into())
                }
            }
            Operation::Release => {
                held = None;
                Ok(())
            }
            Operation::Snapshot => Ok(()),
            Operation::Compose {
                x,
                y,
                width,
                height,
                solid,
                image_first,
                opacity,
                mask,
                clip,
                isolated,
                cancel,
            } => {
                (|| {
                    if cancel {
                        return Err("cancelled".into());
                    }
                    let len64 = u64::from(width)
                        .checked_mul(u64::from(height))
                        .and_then(|n| n.checked_mul(4))
                        .ok_or("invalid composition size")?;
                    if len64 == 0 || len64 > 16_384 {
                        return Err("invalid composition size".into());
                    }
                    let len = usize::try_from(len64).map_err(|_| "invalid composition size")?;
                    let stride = usize::try_from(u64::from(width) * 4)
                        .map_err(|_| "invalid composition size")?;
                    let sample = session.latest().ok_or("no latest sample")?;
                    if latest_rect != Some((x, y, width, height, stride))
                        || sample.bytes().len() != len
                    {
                        return Err("invalid composition size".into());
                    }
                    // Retained result and temporary fixture storage have distinct lifetimes.
                    let output_lease = SamplerStorageLease::reserve(&domain, len64)?;
                    let transient = len64
                        .checked_mul(2)
                        .and_then(|n| n.checked_add(len64 / 4))
                        .ok_or("invalid composition size")?;
                    let _transient_lease = SamplerStorageLease::reserve(&domain, transient)?;
                    // Three nodes, two initialized output/pass planes and two
                    // RGBA inputs plus a byte mask cost at most five RGBA lengths.
                    // Reserve before initializing any fixture storage.
                    let admitted_work = (len as u64).checked_mul(5).ok_or("work overflow")?;
                    let _work = SamplerWorkLease::reserve(&domain, 0, admitted_work)?;
                    let mut solid_bytes = Vec::new();
                    solid_bytes
                        .try_reserve_exact(len)
                        .map_err(|_| "solid allocation failed")?;
                    for _ in 0..len / 4 {
                        solid_bytes.extend_from_slice(&solid);
                    }
                    let mut mask_bytes = Vec::new();
                    mask_bytes
                        .try_reserve_exact(len / 4)
                        .map_err(|_| "mask allocation failed")?;
                    mask_bytes.resize(len / 4, mask);
                    let rect = Rect {
                        x,
                        y,
                        width,
                        height,
                    };
                    let clip = match clip {
                        Some([cx, cy, cw, ch]) if cw > 0 && ch > 0 => Some(Rect {
                            x: cx,
                            y: cy,
                            width: cw as u32,
                            height: ch as u32,
                        }),
                        Some(_) => return Err("invalid clip".into()),
                        None => None,
                    };
                    let image = || Layer {
                        content: Content::Plane(Plane {
                            rect,
                            stride,
                            bytes: sample.bytes(),
                        }),
                        clip,
                        mask: Some(Mask {
                            rect,
                            stride: width as usize,
                            bytes: &mask_bytes,
                        }),
                        opacity: if isolated { 255 } else { opacity },
                    };
                    let background = || Layer {
                        content: Content::Plane(Plane {
                            rect,
                            stride,
                            bytes: &solid_bytes,
                        }),
                        clip: None,
                        mask: None,
                        opacity: 255,
                    };
                    let children = [image()];
                    let image_layer = if isolated {
                        Layer {
                            content: Content::Group(&children),
                            clip: None,
                            mask: None,
                            opacity,
                        }
                    } else {
                        image()
                    };
                    let layers = if image_first {
                        vec![image_layer, background()]
                    } else {
                        vec![background(), image_layer]
                    };
                    let token = CancellationToken::new();
                    let limits = || Limits {
                        max_bytes: 65_536,
                        max_work: 1_000_000,
                        parent_bytes: 0,
                    };
                    let (_, work) = grid::estimate(rect, stride, &layers, limits(), Some(&token))
                        .map_err(str::to_owned)?;
                    if work > admitted_work {
                        return Err("composition work exceeds structural admission".into());
                    }
                    let output = grid::compose(rect, stride, &layers, limits(), Some(&token))
                        .map_err(str::to_owned)?;
                    let excess = output
                        .capacity()
                        .checked_sub(len)
                        .ok_or("invalid composition size")?;
                    let excess_lease = SamplerStorageLease::reserve(&domain, excess as u64)?;
                    frame = Some(output);
                    frame_lease = Some((output_lease, excess_lease));
                    Ok(())
                })()
            }
        };
        reports.push(json!({"ok":result.is_ok(),"error":result.err(),"usage":usage(&domain),"latest":session.latest().is_some(),"held":held.is_some(),"frame":frame.is_some()}));
    }
    let _report = SamplerStorageLease::reserve(&domain, 131_072)?;
    let output =
        serde_json::to_vec(&json!({"reports":reports,"frame":frame,"usage":usage(&domain)}))
            .map_err(|e| e.to_string())?;
    if output.len() > 131_072 {
        return Err("diagnostic response too large".into());
    }
    drop(frame_lease);
    Ok(output)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn session_keeps_last_frame_and_refuses_rebasing() {
        let source = [255, 0, 0, 255];
        let digest = crate::digest(&source);
        let sample = json!({"source_width":1,"source_height":1,"source_sha256":digest,
            "color_space":"srgb-encoded","alpha":"opaque","transform":[1,0,0,1,0,0],"opacity":1,
            "destination":{"x":0,"y":0,"width":1,"height":1,"stride":4},
            "limits":{"max_bytes":1024,"max_work":1024}});
        let request = json!({"source_width":1,"source_height":1,"source_sha256":digest,
            "bytes_limit":1_000_000,"work_limit":1_000_000,"operations":[
            {"op":"sample","descriptor":sample},
            {"op":"compose","x":0,"y":0,"width":1,"height":1,"solid":[0,0,255,255],"image_first":false,"opacity":255,"mask":255},
            {"op":"compose","x":1,"y":0,"width":1,"height":1,"solid":[0,0,255,255],"image_first":false,"opacity":255,"mask":255}
        ]});
        let result: Value = serde_json::from_slice(
            &ordered_diagnostic(&serde_json::to_vec(&request).unwrap(), &source).unwrap(),
        )
        .unwrap();
        assert_eq!(result["reports"][0]["ok"], true);
        assert_eq!(result["reports"][1]["ok"], true);
        assert_eq!(result["reports"][2]["ok"], false);
        assert_eq!(result["frame"], json!([255, 0, 0, 255]));
    }
    #[test]
    fn fixed_width_size_refusals_and_frame_lease_lifetime() {
        let source = [57, 143, 219, 255];
        let digest = crate::digest(&source);
        let sample = json!({"source_width":1,"source_height":1,"source_sha256":digest,
            "color_space":"srgb-encoded","alpha":"opaque","transform":[1,0,0,1,0,0],"opacity":1,
            "destination":{"x":0,"y":0,"width":2048,"height":1,"stride":8192},
            "limits":{"max_bytes":65536,"max_work":1000000}});
        let mut huge_stride = sample.clone();
        huge_stride["destination"]["stride"] = json!(4_294_967_296u64);
        let compose = json!({"op":"compose","x":0,"y":0,"width":2048,"height":1,
            "solid":[0,0,0,0],"image_first":false,"opacity":255,"mask":255});
        let huge_compose = json!({"op":"compose","x":0,"y":0,"width":65536,"height":65536,
            "solid":[0,0,0,0],"image_first":false,"opacity":255,"mask":255});
        let request = json!({"source_width":1,"source_height":1,"source_sha256":digest,
            "bytes_limit":150000,"work_limit":1000000,"operations":[
            {"op":"sample","descriptor":sample},compose,
            {"op":"sample","descriptor":huge_stride},huge_compose]});
        let result: Value = serde_json::from_slice(
            &ordered_diagnostic(&serde_json::to_vec(&request).unwrap(), &source).unwrap(),
        )
        .unwrap();
        assert_eq!(result["reports"][0]["ok"], true);
        assert_eq!(result["reports"][1]["ok"], true);
        assert_eq!(
            result["reports"][2]["error"],
            "invalid size or resource limit"
        );
        assert_eq!(result["reports"][3]["error"], "invalid composition size");
        assert_eq!(result["reports"][1]["usage"], result["reports"][2]["usage"]);
        assert_eq!(result["reports"][1]["usage"], result["reports"][3]["usage"]);
        assert_eq!(result["frame"].as_array().unwrap().len(), 8192);
    }
}
