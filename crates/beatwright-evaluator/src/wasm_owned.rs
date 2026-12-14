//! Experimental JSON lifecycle bridge. Build with `--features owned-bridge`.
use crate::{
    wire::strict_json, CancellationToken, EvaluationError, OwnedKind, OwnedRegistry, MAX_BYTES,
};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::sync::{Mutex, OnceLock};

const MAX_BUFFER_BYTES: usize = MAX_BYTES * 4;
const MAX_BUFFERS: usize = 256;
struct Buffers {
    next: u32,
    bytes: usize,
    entries: HashMap<u32, Box<[u8]>>,
}
impl Buffers {
    fn new() -> Self {
        Self {
            next: 1,
            bytes: 0,
            entries: HashMap::new(),
        }
    }
    fn insert(&mut self, bytes: Box<[u8]>) -> Option<u32> {
        if !self.can_insert(bytes.len()) {
            return None;
        }
        let id = self.next;
        self.next = id.checked_add(1)?;
        self.bytes += bytes.len();
        self.entries.insert(id, bytes);
        Some(id)
    }
    fn can_insert(&self, len: usize) -> bool {
        len <= MAX_BYTES
            && self.entries.len() < MAX_BUFFERS
            && self
                .bytes
                .checked_add(len)
                .is_some_and(|n| n <= MAX_BUFFER_BYTES)
            && self.next < u32::MAX
    }
    fn remove(&mut self, id: u32) -> bool {
        match self.entries.remove(&id) {
            Some(bytes) => {
                self.bytes -= bytes.len();
                true
            }
            None => false,
        }
    }
}
static BUFFERS: OnceLock<Mutex<Buffers>> = OnceLock::new();
fn buffers() -> &'static Mutex<Buffers> {
    BUFFERS.get_or_init(|| Mutex::new(Buffers::new()))
}
static REGISTRY: OnceLock<Option<OwnedRegistry>> = OnceLock::new();
fn registry() -> Option<&'static OwnedRegistry> {
    REGISTRY.get_or_init(|| OwnedRegistry::new().ok()).as_ref()
}

#[no_mangle]
pub extern "C" fn bw_owned_alloc(len: u32) -> u32 {
    let len = len as usize;
    let mut b = buffers().lock().unwrap();
    if !b.can_insert(len) {
        return 0;
    }
    b.insert(vec![0; len].into_boxed_slice()).unwrap_or(0)
}
#[no_mangle]
pub extern "C" fn bw_owned_ptr(id: u32) -> u32 {
    buffers()
        .lock()
        .unwrap()
        .entries
        .get(&id)
        .map_or(0, |b| b.as_ptr() as u32)
}
#[no_mangle]
pub extern "C" fn bw_owned_len(id: u32) -> u32 {
    buffers()
        .lock()
        .unwrap()
        .entries
        .get(&id)
        .map_or(0, |b| b.len() as u32)
}
#[no_mangle]
pub extern "C" fn bw_owned_drop(id: u32) -> u32 {
    u32::from(buffers().lock().unwrap().remove(id))
}
#[no_mangle]
pub extern "C" fn bw_owned_drop_buffer(id: u32) -> u32 {
    bw_owned_drop(id)
}
fn get_buffer(id: &str) -> Result<Vec<u8>, String> {
    let parsed = id.parse::<u32>().map_err(|_| "invalid buffer ID")?;
    if parsed == 0 || parsed.to_string() != id {
        return Err("invalid buffer ID".into());
    }
    buffers()
        .lock()
        .unwrap()
        .entries
        .get(&parsed)
        .map(|b| b.to_vec())
        .ok_or("stale buffer ID".into())
}
fn field<'a>(v: &'a Value, key: &str) -> Result<&'a str, String> {
    v.get(key)
        .and_then(Value::as_str)
        .ok_or_else(|| format!("missing {key}"))
}
fn command(v: &Value) -> Result<Value, EvaluationError> {
    let Some(reg) = registry() else {
        return Err("owner IDs exhausted".into());
    };
    let op = field(v, "op")?;
    let expected: &[&str] = match op {
        "load" => &["op", "bytes"],
        "evaluate" => &["op", "selection", "bytes"],
        "select" => &["op", "plan", "outputs"],
        "read" => &["op", "handle"],
        "drop" => &["op", "handle", "kind"],
        "stats" => &["op"],
        _ => return Err("unknown operation".into()),
    };
    let object = v.as_object().ok_or("command must be an object")?;
    if object.len() != expected.len() || object.keys().any(|key| !expected.contains(&key.as_str()))
    {
        return Err("invalid command fields".into());
    }
    match op {
        "load" => {
            let bytes = get_buffer(field(v, "bytes")?)?;
            let id = reg.load_with_token(&bytes, &CancellationToken::with_host_poll())?;
            Ok(json!({"status":"ok","handle":id,"kind":"plan"}))
        }
        "select" => {
            let outputs: Vec<String> =
                serde_json::from_value(v.get("outputs").cloned().ok_or("missing outputs")?)
                    .map_err(|_| "invalid outputs")?;
            let id = reg.select_with_token(
                field(v, "plan")?,
                &outputs,
                &CancellationToken::with_host_poll(),
            )?;
            Ok(json!({"status":"ok","handle":id,"kind":"selection"}))
        }
        "evaluate" => {
            let bytes = get_buffer(field(v, "bytes")?)?;
            let id = reg.evaluate(
                field(v, "selection")?,
                &bytes,
                &CancellationToken::with_host_poll(),
            )?;
            Ok(json!({"status":"ok","handle":id,"kind":"result"}))
        }
        "read" => {
            let bytes = reg.read_result(field(v, "handle")?)?;
            let id = buffers()
                .lock()
                .unwrap()
                .insert(bytes.into_boxed_slice())
                .ok_or("buffer admission limit")?;
            Ok(json!({"status":"ok","buffer":id.to_string()}))
        }
        "drop" => {
            let kind = match field(v, "kind")? {
                "plan" => OwnedKind::Plan,
                "selection" => OwnedKind::Selection,
                "result" => OwnedKind::Result,
                _ => return Err("invalid kind".into()),
            };
            reg.drop_handle(field(v, "handle")?, kind)?;
            Ok(json!({"status":"ok"}))
        }
        "stats" => {
            let (plans, selections, results) = reg.counts();
            let b = buffers().lock().unwrap();
            Ok(
                json!({"status":"ok","stats":{"plans":plans,"selections":selections,"results":results,"buffers":b.entries.len(),"buffer_bytes":b.bytes}}),
            )
        }
        _ => unreachable!(),
    }
}
#[no_mangle]
pub extern "C" fn bw_owned_dispatch(input_id: u32) -> u32 {
    let input = {
        let b = buffers().lock().unwrap();
        match b.entries.get(&input_id) {
            Some(x) => x.to_vec(),
            None => return 0,
        }
    };
    // Reserve the reply ID before any operation can publish a new handle.
    let reply_id = {
        let mut b = buffers().lock().unwrap();
        match b.insert(vec![0; 4096].into_boxed_slice()) {
            Some(x) => x,
            None => return 0,
        }
    };
    let response = match strict_json(&input) {
        Ok(v) => match command(&v) {
            Ok(v) => v,
            Err(EvaluationError::Cancelled) => json!({"status":"cancelled"}),
            Err(EvaluationError::Request(e)) => json!({"status":"error","error":e}),
        },
        Err(e) => json!({"status":"error","error":format!("invalid command JSON: {e}")}),
    };
    let mut bytes = serde_json::to_vec(&response).unwrap_or_default();
    let mut b = buffers().lock().unwrap();
    if bytes.len() > MAX_BYTES || b.bytes - 4096 + bytes.len() > MAX_BUFFER_BYTES {
        bytes = br#"{"status":"error","error":"diagnostic response admission limit","diagnostic_truncated":true}"#.to_vec();
    }
    b.bytes -= 4096;
    b.bytes += bytes.len();
    b.entries.insert(reply_id, bytes.into_boxed_slice());
    reply_id
}

// Shared bounded byte transport for experimental raster commands.
/// Refuse an oversized input while holding the same lock used to access it.
/// The caller-owned buffer remains in the table in every case.
pub(crate) fn raster_buffer_read_bounded(id: u32, max_bytes: usize) -> Result<Option<Vec<u8>>, ()> {
    let buffers = buffers().lock().unwrap();
    let Some(bytes) = buffers.entries.get(&id) else {
        return Ok(None);
    };
    if bytes.len() > max_bytes {
        return Err(());
    }
    Ok(Some(bytes.to_vec()))
}
/// Check exact source length under the buffer lock before copying either short or long input.
pub(crate) fn raster_buffer_read_exact(id: u32, expected: usize) -> Result<Option<Vec<u8>>, ()> {
    let buffers = buffers().lock().unwrap();
    let Some(bytes) = buffers.entries.get(&id) else {
        return Ok(None);
    };
    if bytes.len() != expected {
        return Err(());
    }
    Ok(Some(bytes.to_vec()))
}
pub(crate) fn raster_buffer_reserve() -> Option<u32> {
    buffers()
        .lock()
        .unwrap()
        .insert(vec![0; 4096].into_boxed_slice())
}
pub(crate) fn raster_buffer_reply(id: u32, bytes: Vec<u8>) {
    let mut b = buffers().lock().unwrap();
    let old = b.entries.get(&id).map_or(0, |v| v.len());
    let bytes = if bytes.len() <= MAX_BYTES && b.bytes - old + bytes.len() <= MAX_BUFFER_BYTES {
        bytes
    } else {
        br#"{"status":"error","error":"response admission limit"}"#.to_vec()
    };
    b.bytes = b.bytes - old + bytes.len();
    b.entries.insert(id, bytes.into_boxed_slice());
}
pub(crate) fn raster_buffer_insert(bytes: &[u8]) -> Option<u32> {
    let mut b = buffers().lock().unwrap();
    if !b.can_insert(bytes.len()) {
        return None;
    }
    b.insert(bytes.to_vec().into_boxed_slice())
}

#[cfg(test)]
mod raster_bounded_buffer_tests {
    use super::*;
    use crate::raster_owner::MAX_HANDLE_BYTES;
    use crate::raster_wire::MAX_COMMAND;

    #[test]
    fn limits_refuse_before_copy_and_keep_caller_buffer() {
        let command = bw_owned_alloc(4 * 1024 * 1024);
        assert_ne!(command, 0);
        assert!(raster_buffer_read_bounded(command, MAX_COMMAND).is_err());
        assert_eq!(bw_owned_len(command), 4 * 1024 * 1024);
        assert!(raster_buffer_read_bounded(command, 4 * 1024 * 1024)
            .unwrap()
            .is_some());
        assert_eq!(bw_owned_drop(command), 1);
        let handle = bw_owned_alloc((MAX_HANDLE_BYTES + 1) as u32);
        assert_ne!(handle, 0);
        assert!(raster_buffer_read_bounded(handle, MAX_HANDLE_BYTES).is_err());
        assert_eq!(bw_owned_len(handle), (MAX_HANDLE_BYTES + 1) as u32);
        assert!(raster_buffer_read_exact(handle, MAX_HANDLE_BYTES + 2).is_err());
        assert_eq!(bw_owned_len(handle), (MAX_HANDLE_BYTES + 1) as u32);
        assert_eq!(bw_owned_drop(handle), 1);
        assert!(raster_buffer_read_bounded(handle, MAX_HANDLE_BYTES)
            .unwrap()
            .is_none());
    }
}
