//! Experimental raster ABI using the owned bridge's bounded byte buffers.
use crate::raster_owner::MAX_HANDLE_BYTES;
use crate::raster_storage::{RasterFormat, RasterGeometry};
use crate::raster_wire::{RasterError, RasterWireOwner, MAX_COMMAND};
use crate::wasm_owned::{
    raster_buffer_insert, raster_buffer_read_bounded, raster_buffer_read_exact,
    raster_buffer_reply, raster_buffer_reserve,
};
use crate::{CancellationToken, ResourceDomain, ResourceLimitsV1, SamplerLimits};
use serde_json::json;
use std::collections::HashMap;
use std::sync::{Mutex, OnceLock};
struct Owners {
    next: u32,
    entries: HashMap<u32, RasterWireOwner>,
}
static OWNERS: OnceLock<Mutex<Owners>> = OnceLock::new();
fn owners() -> &'static Mutex<Owners> {
    OWNERS.get_or_init(|| {
        Mutex::new(Owners {
            next: 1,
            entries: HashMap::new(),
        })
    })
}
#[no_mangle]
pub extern "C" fn bw_raster_create(bytes: u32, work: u32) -> u32 {
    let mut o = owners().lock().unwrap();
    if o.entries.len() >= 32 || o.next == u32::MAX {
        return 0;
    }
    let limits = ResourceLimitsV1 {
        plans: 1,
        selections: 1,
        results: 1,
        active_calls: 1,
        plan_wire_bytes: 1,
    };
    let Ok(domain) = ResourceDomain::with_sampler_limits(
        limits,
        SamplerLimits {
            bytes: u64::from(bytes),
            work: u64::from(work),
        },
    ) else {
        return 0;
    };
    let Ok(owner) = RasterWireOwner::new(domain) else {
        return 0;
    };
    let id = o.next;
    o.next += 1;
    o.entries.insert(id, owner);
    id
}
#[no_mangle]
pub extern "C" fn bw_raster_share(id: u32) -> u32 {
    let mut o = owners().lock().unwrap();
    if o.entries.len() >= 32 || o.next == u32::MAX {
        return 0;
    }
    let Some(existing) = o.entries.get(&id) else {
        return 0;
    };
    let Ok(owner) = existing.shared_owner() else {
        return 0;
    };
    let result = o.next;
    o.next += 1;
    o.entries.insert(result, owner);
    result
}
#[no_mangle]
pub extern "C" fn bw_raster_close(id: u32) -> u32 {
    match owners().lock().unwrap().entries.remove(&id) {
        Some(o) => {
            o.close();
            1
        }
        None => 0,
    }
}
fn respond(f: impl FnOnce() -> Result<Vec<u8>, RasterError>) -> u32 {
    let Some(id) = raster_buffer_reserve() else {
        return 0;
    };
    let response = match f() {
        Ok(v) => v,
        Err(e) => serde_json::to_vec(&json!({"status":"error","error":e.to_string()})).unwrap(),
    };
    raster_buffer_reply(id, response);
    id
}
#[no_mangle]
pub extern "C" fn bw_raster_dispatch(owner: u32, input: u32) -> u32 {
    respond(|| {
        let input = raster_buffer_read_bounded(input, MAX_COMMAND)
            .map_err(|_| "command byte limit")?
            .ok_or("unknown input buffer")?;
        let o = owners().lock().unwrap();
        let o = o.entries.get(&owner).ok_or("unknown raster owner")?;
        o.command(&input, Some(&CancellationToken::with_host_poll()))
    })
}
#[no_mangle]
pub extern "C" fn bw_raster_ingest(owner: u32, width: u32, height: u32, input: u32) -> u32 {
    respond(|| {
        let stride = width.checked_mul(4).ok_or("source row overflow")?;
        let expected = RasterGeometry {
            format: RasterFormat::Rgba8,
            x: 0,
            y: 0,
            width,
            height,
            stride,
        }
        .byte_len()?;
        let input = raster_buffer_read_exact(input, expected)
            .map_err(|_| "source byte length mismatch")?
            .ok_or("unknown input buffer")?;
        let o = owners().lock().unwrap();
        let o = o.entries.get(&owner).ok_or("unknown raster owner")?;
        let h = o.ingest_rgba(
            width,
            height,
            &input,
            Some(&CancellationToken::with_host_poll()),
        )?;
        Ok(serde_json::to_vec(&json!({"status":"ok","handle":h})).unwrap())
    })
}
#[no_mangle]
pub extern "C" fn bw_raster_ingest_png(owner: u32, input: u32) -> u32 {
    respond(|| {
        let input = raster_buffer_read_bounded(input, crate::png_source::MAX_PNG_BYTES)
            .map_err(|_| "PNG encoded byte limit")?
            .ok_or("unknown input buffer")?;
        let owners = owners().lock().unwrap();
        let owner = owners.entries.get(&owner).ok_or("unknown raster owner")?;
        owner.ingest_png(&input, Some(&CancellationToken::with_host_poll()))
    })
}
#[no_mangle]
pub extern "C" fn bw_raster_ingest_alpha(owner: u32, width: u32, height: u32, input: u32) -> u32 {
    respond(|| {
        let expected = RasterGeometry {
            format: RasterFormat::Alpha8,
            x: 0,
            y: 0,
            width,
            height,
            stride: width,
        }
        .byte_len()?;
        if expected > 4 * 1024 * 1024 {
            return Err("alpha pixel limit".into());
        }
        let input = raster_buffer_read_exact(input, expected)
            .map_err(|_| "alpha byte length mismatch")?
            .ok_or("unknown input buffer")?;
        let owners = owners().lock().unwrap();
        let owner = owners.entries.get(&owner).ok_or("unknown raster owner")?;
        owner.ingest_alpha(
            width,
            height,
            &input,
            Some(&CancellationToken::with_host_poll()),
        )
    })
}
#[no_mangle]
pub extern "C" fn bw_raster_read(owner: u32, input: u32) -> u32 {
    respond(|| {
        let input = raster_buffer_read_bounded(input, MAX_HANDLE_BYTES)
            .map_err(|_| "invalid raster handle")?
            .ok_or("unknown input buffer")?;
        let handle = std::str::from_utf8(&input).map_err(|_| "invalid handle encoding")?;
        let o = owners().lock().unwrap();
        let o = o.entries.get(&owner).ok_or("unknown raster owner")?;
        let view = o.view(handle)?;
        let g = view.geometry();
        let buffer = raster_buffer_insert(view.bytes()).ok_or("buffer admission limit")?;
        Ok(serde_json::to_vec(&json!({"status":"ok","buffer":buffer.to_string(),"geometry":{"x":g.x,"y":g.y,"width":g.width,"height":g.height,"stride":g.stride}})).unwrap())
    })
}
