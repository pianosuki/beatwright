//! Private experimental owner for streaming raster resources, outside the foreign ABI.
use crate::raster_bridge::RasterProfile;
use crate::raster_operators::{OperatorLayer, OperatorRequest, StreamingRasterSession};
use crate::raster_storage::{
    AlphaIdentity, OwnedAlphaSource, OwnedRaster, OwnedRasterSource, RasterGeometry,
};
use crate::{CancellationToken, ResourceDomain};
use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};

pub(crate) const MAX_HANDLE_BYTES: usize = 64;
const VERSION: u8 = 1;
const LIMIT: usize = 256;
static NEXT_OWNER: AtomicU64 = AtomicU64::new(1);

macro_rules! handle {
    ($name:ident, $tag:literal) => {
        #[derive(Clone, Debug, PartialEq, Eq)]
        pub struct $name {
            owner: u64,
            version: u8,
            id: u64,
        }
        impl $name {
            pub fn encode(&self) -> String {
                format!("{}:{}:{}:{}", self.owner, $tag, self.version, self.id)
            }
        }
    };
}
handle!(SourceHandle, "s");
handle!(AlphaHandle, "a");
handle!(RequestHandle, "r");
handle!(SessionHandle, "n");
handle!(FrameHandle, "f");
handle!(TransportHandle, "t");

macro_rules! release_method {
    ($plain:ident, $cancellable:ident, $handle:ty, $field:ident) => {
        pub fn $plain(&self, h: &$handle) -> Result<(), String> {
            self.$cancellable(h, None)
        }
        pub fn $cancellable(
            &self,
            h: &$handle,
            token: Option<&CancellationToken>,
        ) -> Result<(), String> {
            let mut e = self.lock_with_token(token)?;
            e.check(h.owner, self.owner, h.version)?;
            cancelled(token)?;
            release(&mut e.$field, h.id)
        }
    };
}

struct Entries {
    closed: bool,
    next: u64,
    sources: HashMap<u64, OwnedRasterSource>,
    alphas: HashMap<u64, OwnedAlphaSource>,
    requests: HashMap<u64, Arc<OperatorRequest>>,
    sessions: HashMap<u64, StreamingRasterSession>,
    frames: HashMap<u64, OwnedRaster>,
    transports: HashMap<u64, OwnedRaster>,
}
impl Entries {
    fn next(&mut self) -> Result<u64, String> {
        if self.closed {
            return Err("raster owner closed".into());
        }
        let id = self.next;
        self.next = id.checked_add(1).ok_or("raster handle IDs exhausted")?;
        Ok(id)
    }
    fn check(&self, owner: u64, actual: u64, version: u8) -> Result<(), String> {
        if self.closed {
            return Err("raster owner closed".into());
        }
        if owner != actual || version != VERSION {
            return Err("foreign or unsupported raster handle".into());
        }
        Ok(())
    }
}
fn reserve<T>(table: &mut HashMap<u64, T>) -> Result<(), String> {
    if table.len() >= LIMIT {
        return Err("raster handle limit".into());
    }
    table
        .try_reserve(1)
        .map_err(|_| "raster handle allocation failed".into())
}
fn release<T>(table: &mut HashMap<u64, T>, id: u64) -> Result<(), String> {
    if table.remove(&id).is_none() {
        return Err("unknown raster handle".into());
    }
    if table.is_empty() {
        *table = HashMap::new();
    }
    Ok(())
}
fn cancelled(token: Option<&CancellationToken>) -> Result<(), String> {
    if token.is_some_and(CancellationToken::is_cancelled) {
        Err("cancelled".into())
    } else {
        Ok(())
    }
}

/// A scoped Rust lease. Copies made by foreign callers are outside domain accounting.
#[derive(Clone)]
pub struct RasterView(OwnedRaster);
impl RasterView {
    pub fn geometry(&self) -> RasterGeometry {
        self.0.geometry()
    }
    pub fn bytes(&self) -> &[u8] {
        self.0.bytes()
    }
}

/// The owner serializes all mutations. Close waits for an admitted operation.
/// Returned views and source clones stay leased until their last Rust owner drops.
/// Each of the six handle tables has a limit of 256 live entries. For read-only
/// views, a successful check under the lock is the linearization point. Those
/// views stay valid even if close begins immediately after the check.
pub struct RasterOwner {
    owner: u64,
    domain: ResourceDomain,
    closing: AtomicBool,
    entries: Mutex<Entries>,
}
impl RasterOwner {
    pub fn new(domain: ResourceDomain) -> Result<Self, String> {
        if domain.sampler_snapshot().is_none() {
            return Err("raster owner requires sampler limits".into());
        }
        let owner = NEXT_OWNER
            .try_update(Ordering::AcqRel, Ordering::Acquire, |n| n.checked_add(1))
            .map_err(|_| "raster owner IDs exhausted")?;
        Ok(Self {
            owner,
            domain,
            closing: AtomicBool::new(false),
            entries: Mutex::new(Entries {
                closed: false,
                next: 1,
                sources: HashMap::new(),
                alphas: HashMap::new(),
                requests: HashMap::new(),
                sessions: HashMap::new(),
                frames: HashMap::new(),
                transports: HashMap::new(),
            }),
        })
    }
    fn lock(&self) -> Result<MutexGuard<'_, Entries>, String> {
        let e = self.entries.lock().unwrap();
        self.check_open()?;
        Ok(e)
    }
    fn lock_with_token(
        &self,
        token: Option<&CancellationToken>,
    ) -> Result<MutexGuard<'_, Entries>, String> {
        let guard = self.lock()?;
        cancelled(token)?;
        Ok(guard)
    }
    fn check_open(&self) -> Result<(), String> {
        if self.closing.load(Ordering::Acquire) {
            Err("raster owner closed".into())
        } else {
            Ok(())
        }
    }
    pub fn usage_snapshot(&self) -> Result<crate::SamplerUse, String> {
        self.usage_snapshot_with_token(None)
    }
    pub fn usage_snapshot_with_token(
        &self,
        token: Option<&CancellationToken>,
    ) -> Result<crate::SamplerUse, String> {
        let _guard = self.lock_with_token(token)?;
        self.domain
            .sampler_snapshot()
            .ok_or_else(|| "sampler limits unavailable".into())
    }
    /// Accept tightly packed opaque RGBA directly from the caller, without
    /// recording codec provenance.
    pub fn ingest_source(
        &self,
        width: u32,
        height: u32,
        bytes: &[u8],
        token: Option<&CancellationToken>,
    ) -> Result<SourceHandle, String> {
        let stride = width.checked_mul(4).ok_or("source row overflow")?;
        let geometry = RasterGeometry {
            format: crate::raster_storage::RasterFormat::Rgba8,
            x: 0,
            y: 0,
            width,
            height,
            stride,
        };
        if geometry.byte_len()? != bytes.len() {
            return Err("source byte length mismatch".into());
        }
        let mut e = self.lock_with_token(token)?;
        reserve(&mut e.sources)?;
        let id = e.next()?;
        let source = OwnedRasterSource::decode_cold(
            &self.domain,
            width,
            height,
            bytes.len() as u64,
            token,
            |out| {
                if out.len() != bytes.len() {
                    return Err("source byte length mismatch".into());
                }
                out.copy_from_slice(bytes);
                Ok(())
            },
        )?;
        cancelled(token)?;
        self.check_open()?;
        e.sources.insert(id, source);
        Ok(SourceHandle {
            owner: self.owner,
            version: VERSION,
            id,
        })
    }
    pub fn source(&self, h: &SourceHandle) -> Result<OwnedRasterSource, String> {
        self.source_with_token(h, None)
    }
    pub fn ingest_alpha(
        &self,
        width: u32,
        height: u32,
        bytes: &[u8],
        token: Option<&CancellationToken>,
    ) -> Result<(AlphaHandle, AlphaIdentity), String> {
        let mut entries = self.lock_with_token(token)?;
        reserve(&mut entries.alphas)?;
        let alpha = OwnedAlphaSource::ingest(&self.domain, width, height, bytes, token)?;
        let identity = alpha.identity().clone();
        cancelled(token)?;
        self.check_open()?;
        let id = entries.next()?;
        entries.alphas.insert(id, alpha);
        Ok((
            AlphaHandle {
                owner: self.owner,
                version: VERSION,
                id,
            },
            identity,
        ))
    }
    pub fn alpha_with_token(
        &self,
        h: &AlphaHandle,
        token: Option<&CancellationToken>,
    ) -> Result<OwnedAlphaSource, String> {
        let entries = self.lock_with_token(token)?;
        entries.check(h.owner, self.owner, h.version)?;
        entries
            .alphas
            .get(&h.id)
            .cloned()
            .ok_or_else(|| "unknown raster handle".into())
    }
    pub fn source_with_token(
        &self,
        h: &SourceHandle,
        token: Option<&CancellationToken>,
    ) -> Result<OwnedRasterSource, String> {
        let e = self.lock_with_token(token)?;
        e.check(h.owner, self.owner, h.version)?;
        e.sources
            .get(&h.id)
            .cloned()
            .ok_or_else(|| "unknown raster handle".into())
    }
    /// Decode a strict PNG. The codec derives both encoded and decoded identities
    /// from the input itself.
    pub fn ingest_png(
        &self,
        bytes: &[u8],
        token: Option<&CancellationToken>,
    ) -> Result<(SourceHandle, crate::png_source::PngSourceIdentity), String> {
        let mut entries = self.lock_with_token(token)?;
        reserve(&mut entries.sources)?;
        let decoded = crate::png_source::PngSource::decode(&self.domain, bytes, token)?;
        let identity = decoded.identity().clone();
        let source = decoded.source();
        cancelled(token)?;
        self.check_open()?;
        let id = entries.next()?;
        entries.sources.insert(id, source);
        Ok((
            SourceHandle {
                owner: self.owner,
                version: VERSION,
                id,
            },
            identity,
        ))
    }
    pub fn png_identity(
        &self,
        handle: &SourceHandle,
        token: Option<&CancellationToken>,
    ) -> Result<Option<crate::png_source::PngSourceIdentity>, String> {
        let entries = self.lock_with_token(token)?;
        entries.check(handle.owner, self.owner, handle.version)?;
        entries
            .sources
            .get(&handle.id)
            .map(|source| source.png_identity().cloned())
            .ok_or_else(|| "unknown raster handle".into())
    }
    pub fn create_request(
        &self,
        geometry: RasterGeometry,
        profile: RasterProfile,
        layers: Vec<OperatorLayer>,
        token: Option<&CancellationToken>,
    ) -> Result<RequestHandle, String> {
        let mut e = self.lock_with_token(token)?;
        reserve(&mut e.requests)?;
        let id = e.next()?;
        let request = Arc::new(OperatorRequest::new_streaming(
            self.domain.clone(),
            geometry,
            profile,
            layers,
            token,
        )?);
        cancelled(token)?;
        self.check_open()?;
        e.requests.insert(id, request);
        Ok(RequestHandle {
            owner: self.owner,
            version: VERSION,
            id,
        })
    }
    pub fn create_session(&self, h: &RequestHandle) -> Result<SessionHandle, String> {
        self.create_session_with_token(h, None)
    }
    pub fn create_session_with_token(
        &self,
        h: &RequestHandle,
        token: Option<&CancellationToken>,
    ) -> Result<SessionHandle, String> {
        let mut e = self.lock_with_token(token)?;
        e.check(h.owner, self.owner, h.version)?;
        let request = e
            .requests
            .get(&h.id)
            .cloned()
            .ok_or("unknown raster handle")?;
        reserve(&mut e.sessions)?;
        let id = e.next()?;
        cancelled(token)?;
        self.check_open()?;
        e.sessions
            .insert(id, StreamingRasterSession::new_shared(request));
        Ok(SessionHandle {
            owner: self.owner,
            version: VERSION,
            id,
        })
    }
    /// A replacement request and its frame commit together inside the session.
    pub fn render(
        &self,
        h: &SessionHandle,
        replacement: Option<&RequestHandle>,
        token: Option<&CancellationToken>,
    ) -> Result<FrameHandle, String> {
        let mut e = self.lock_with_token(token)?;
        e.check(h.owner, self.owner, h.version)?;
        let request = if let Some(r) = replacement {
            e.check(r.owner, self.owner, r.version)?;
            Some(
                e.requests
                    .get(&r.id)
                    .cloned()
                    .ok_or("unknown raster handle")?,
            )
        } else {
            None
        };
        if !e.sessions.contains_key(&h.id) {
            return Err("unknown raster handle".into());
        }
        reserve(&mut e.frames)?;
        let id = e.next()?;
        let session = e.sessions.get_mut(&h.id).unwrap();
        let frame = match request {
            Some(request) => session.replace_shared_request(request, token)?,
            None => session.render(token)?,
        };
        self.check_open()?;
        e.frames.insert(id, frame);
        Ok(FrameHandle {
            owner: self.owner,
            version: VERSION,
            id,
        })
    }
    pub fn frame(&self, h: &FrameHandle) -> Result<RasterView, String> {
        let e = self.lock()?;
        e.check(h.owner, self.owner, h.version)?;
        e.frames
            .get(&h.id)
            .cloned()
            .map(RasterView)
            .ok_or_else(|| "unknown raster handle".into())
    }
    pub fn transport_copy(
        &self,
        h: &FrameHandle,
        token: Option<&CancellationToken>,
    ) -> Result<TransportHandle, String> {
        let mut e = self.lock_with_token(token)?;
        e.check(h.owner, self.owner, h.version)?;
        let frame = e
            .frames
            .get(&h.id)
            .cloned()
            .ok_or("unknown raster handle")?;
        reserve(&mut e.transports)?;
        let id = e.next()?;
        let copy = frame.transport_copy(&self.domain, token)?;
        cancelled(token)?;
        self.check_open()?;
        e.transports.insert(id, copy);
        Ok(TransportHandle {
            owner: self.owner,
            version: VERSION,
            id,
        })
    }
    pub fn transport(&self, h: &TransportHandle) -> Result<RasterView, String> {
        let e = self.lock()?;
        e.check(h.owner, self.owner, h.version)?;
        e.transports
            .get(&h.id)
            .cloned()
            .map(RasterView)
            .ok_or_else(|| "unknown raster handle".into())
    }
    release_method!(
        release_source,
        release_source_with_token,
        SourceHandle,
        sources
    );
    release_method!(release_alpha, release_alpha_with_token, AlphaHandle, alphas);
    release_method!(
        release_request,
        release_request_with_token,
        RequestHandle,
        requests
    );
    release_method!(
        release_session,
        release_session_with_token,
        SessionHandle,
        sessions
    );
    release_method!(release_frame, release_frame_with_token, FrameHandle, frames);
    release_method!(
        release_transport,
        release_transport_with_token,
        TransportHandle,
        transports
    );
    fn decode_id(&self, wire: &str, tag: &str) -> Result<u64, String> {
        if wire.len() > MAX_HANDLE_BYTES {
            return Err("invalid raster handle".into());
        }
        let mut parts = wire.split(':');
        let (Some(owner), Some(kind), Some(version), Some(id), None) = (
            parts.next(),
            parts.next(),
            parts.next(),
            parts.next(),
            parts.next(),
        ) else {
            return Err("invalid raster handle".into());
        };
        let n: u64 = id.parse().map_err(|_| "invalid raster handle")?;
        if owner != self.owner.to_string()
            || kind != tag
            || version != VERSION.to_string()
            || n == 0
            || id != n.to_string()
        {
            return Err("foreign or unsupported raster handle".into());
        }
        Ok(n)
    }
    pub fn decode_source(&self, wire: &str) -> Result<SourceHandle, String> {
        self.decode_source_with_token(wire, None)
    }
    pub fn decode_alpha(&self, wire: &str) -> Result<AlphaHandle, String> {
        self.decode_alpha_with_token(wire, None)
    }
    pub fn decode_alpha_with_token(
        &self,
        wire: &str,
        token: Option<&CancellationToken>,
    ) -> Result<AlphaHandle, String> {
        let entries = self.lock_with_token(token)?;
        let id = self.decode_id(wire, "a")?;
        if !entries.alphas.contains_key(&id) {
            return Err("unknown raster handle".into());
        }
        Ok(AlphaHandle {
            owner: self.owner,
            version: VERSION,
            id,
        })
    }
    pub fn decode_source_with_token(
        &self,
        wire: &str,
        token: Option<&CancellationToken>,
    ) -> Result<SourceHandle, String> {
        let e = self.lock_with_token(token)?;
        let id = self.decode_id(wire, "s")?;
        if !e.sources.contains_key(&id) {
            return Err("unknown raster handle".into());
        }
        Ok(SourceHandle {
            owner: self.owner,
            version: VERSION,
            id,
        })
    }
    pub fn decode_request(&self, wire: &str) -> Result<RequestHandle, String> {
        self.decode_request_with_token(wire, None)
    }
    pub fn decode_request_with_token(
        &self,
        wire: &str,
        token: Option<&CancellationToken>,
    ) -> Result<RequestHandle, String> {
        let e = self.lock_with_token(token)?;
        let id = self.decode_id(wire, "r")?;
        if !e.requests.contains_key(&id) {
            return Err("unknown raster handle".into());
        }
        Ok(RequestHandle {
            owner: self.owner,
            version: VERSION,
            id,
        })
    }
    pub fn decode_session(&self, wire: &str) -> Result<SessionHandle, String> {
        self.decode_session_with_token(wire, None)
    }
    pub fn decode_session_with_token(
        &self,
        wire: &str,
        token: Option<&CancellationToken>,
    ) -> Result<SessionHandle, String> {
        let e = self.lock_with_token(token)?;
        let id = self.decode_id(wire, "n")?;
        if !e.sessions.contains_key(&id) {
            return Err("unknown raster handle".into());
        }
        Ok(SessionHandle {
            owner: self.owner,
            version: VERSION,
            id,
        })
    }
    pub fn decode_frame(&self, wire: &str) -> Result<FrameHandle, String> {
        self.decode_frame_with_token(wire, None)
    }
    pub fn decode_frame_with_token(
        &self,
        wire: &str,
        token: Option<&CancellationToken>,
    ) -> Result<FrameHandle, String> {
        let e = self.lock_with_token(token)?;
        let id = self.decode_id(wire, "f")?;
        if !e.frames.contains_key(&id) {
            return Err("unknown raster handle".into());
        }
        Ok(FrameHandle {
            owner: self.owner,
            version: VERSION,
            id,
        })
    }
    pub fn decode_transport(&self, wire: &str) -> Result<TransportHandle, String> {
        self.decode_transport_with_token(wire, None)
    }
    pub fn decode_transport_with_token(
        &self,
        wire: &str,
        token: Option<&CancellationToken>,
    ) -> Result<TransportHandle, String> {
        let e = self.lock_with_token(token)?;
        let id = self.decode_id(wire, "t")?;
        if !e.transports.contains_key(&id) {
            return Err("unknown raster handle".into());
        }
        Ok(TransportHandle {
            owner: self.owner,
            version: VERSION,
            id,
        })
    }
    pub fn close(&self) {
        self.closing.store(true, Ordering::Release);
        let mut e = self.entries.lock().unwrap();
        e.closed = true;
        e.sources = HashMap::new();
        e.alphas = HashMap::new();
        e.requests = HashMap::new();
        e.sessions = HashMap::new();
        e.frames = HashMap::new();
        e.transports = HashMap::new();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::raster_storage::RasterFormat;
    use crate::{ResourceLimitsV1, SamplerLimits};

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
                bytes: 4096,
                work: 4096,
            },
        )
        .unwrap()
    }
    fn geometry() -> RasterGeometry {
        RasterGeometry {
            format: RasterFormat::Rgba8,
            x: 0,
            y: 0,
            width: 2,
            height: 2,
            stride: 8,
        }
    }
    #[test]
    fn png_provenance_follows_retained_source_after_handle_and_owner_close() {
        let domain = ResourceDomain::with_sampler_limits(
            ResourceLimitsV1 {
                plans: 1,
                selections: 1,
                results: 1,
                active_calls: 1,
                plan_wire_bytes: 1,
            },
            SamplerLimits {
                bytes: 1_000_000,
                work: 1_000_000,
            },
        )
        .unwrap();
        let png = [
            137, 80, 78, 71, 13, 10, 26, 10, 0, 0, 0, 13, 73, 72, 68, 82, 0, 0, 0, 1, 0, 0, 0, 1,
            8, 6, 0, 0, 0, 31, 21, 196, 137, 0, 0, 0, 13, 73, 68, 65, 84, 120, 156, 99, 96, 100,
            98, 254, 15, 0, 1, 20, 1, 6, 214, 185, 166, 69, 0, 0, 0, 0, 73, 69, 78, 68, 174, 66,
            96, 130,
        ];
        let owner = RasterOwner::new(domain.clone()).unwrap();
        let (handle, identity) = owner.ingest_png(&png, None).unwrap();
        assert_eq!(
            owner.png_identity(&handle, None).unwrap(),
            Some(identity.clone())
        );
        let retained = owner.source(&handle).unwrap();
        owner.release_source(&handle).unwrap();
        owner.close();
        assert_eq!(retained.png_identity(), Some(&identity));
        assert_eq!(retained.raster().bytes(), &[1, 2, 3, 255]);
        assert_eq!(
            domain.sampler_snapshot().unwrap(),
            crate::SamplerUse { bytes: 4, work: 0 }
        );
        drop(retained);
        assert_eq!(
            domain.sampler_snapshot().unwrap(),
            crate::SamplerUse { bytes: 0, work: 0 }
        );
    }
    #[test]
    fn queued_cancellation_preserves_session_and_all_releases() {
        use std::sync::{mpsc, Arc};
        fn queued(
            owner: &Arc<RasterOwner>,
            operation: impl FnOnce(&RasterOwner, &CancellationToken) -> Result<(), String>
                + Send
                + 'static,
        ) {
            let guard = owner.entries.lock().unwrap();
            let before = (
                guard.next,
                guard.sources.len(),
                guard.requests.len(),
                guard.sessions.len(),
                guard.frames.len(),
                guard.transports.len(),
            );
            let usage = owner.domain.sampler_snapshot().unwrap();
            let (tx, rx) = mpsc::channel();
            let token = CancellationToken::new();
            let child_token = token.clone();
            let child_owner = owner.clone();
            let thread = std::thread::spawn(move || {
                tx.send(()).unwrap();
                operation(&child_owner, &child_token)
            });
            rx.recv().unwrap();
            token.cancel();
            drop(guard);
            assert_eq!(thread.join().unwrap(), Err("cancelled".to_string()));
            let guard = owner.entries.lock().unwrap();
            assert_eq!(
                (
                    guard.next,
                    guard.sources.len(),
                    guard.requests.len(),
                    guard.sessions.len(),
                    guard.frames.len(),
                    guard.transports.len()
                ),
                before
            );
            assert_eq!(owner.domain.sampler_snapshot().unwrap(), usage);
        }
        let owner = Arc::new(RasterOwner::new(domain()).unwrap());
        let source = owner.ingest_source(1, 1, &[1, 2, 3, 255], None).unwrap();
        let request = owner
            .create_request(
                geometry(),
                RasterProfile::ExperimentalStraightEncodedBytes,
                vec![],
                None,
            )
            .unwrap();
        let session = owner.create_session(&request).unwrap();
        let frame = owner.render(&session, None, None).unwrap();
        let transport = owner.transport_copy(&frame, None).unwrap();
        let h = request.clone();
        queued(&owner, move |o, t| {
            o.create_session_with_token(&h, Some(t)).map(|_| ())
        });
        let h = source.clone();
        queued(&owner, move |o, t| o.release_source_with_token(&h, Some(t)));
        let h = request.clone();
        queued(&owner, move |o, t| {
            o.release_request_with_token(&h, Some(t))
        });
        let h = session.clone();
        queued(&owner, move |o, t| {
            o.release_session_with_token(&h, Some(t))
        });
        let h = frame.clone();
        queued(&owner, move |o, t| o.release_frame_with_token(&h, Some(t)));
        let h = transport.clone();
        queued(&owner, move |o, t| {
            o.release_transport_with_token(&h, Some(t))
        });
        queued(&owner, move |o, t| {
            o.usage_snapshot_with_token(Some(t)).map(|_| ())
        });
        let h = source.clone();
        queued(&owner, move |o, t| {
            o.source_with_token(&h, Some(t)).map(|_| ())
        });
        let wire = request.encode();
        queued(&owner, move |o, t| {
            o.decode_request_with_token(&wire, Some(t)).map(|_| ())
        });

        assert!(owner.source(&source).is_ok());
        assert!(owner.decode_request(&request.encode()).is_ok());
        assert!(owner.decode_session(&session.encode()).is_ok());
        assert!(owner.frame(&frame).is_ok());
        assert!(owner.transport(&transport).is_ok());
    }
    #[test]
    fn typed_wire_ownership_and_stale_rejection() {
        let d = domain();
        let a = RasterOwner::new(d.clone()).unwrap();
        let b = RasterOwner::new(d).unwrap();
        let source = a.ingest_source(1, 1, &[1, 2, 3, 255], None).unwrap();
        assert_eq!(a.decode_source(&source.encode()).unwrap(), source);
        assert!(b.decode_source(&source.encode()).is_err());
        assert!(a.decode_request(&source.encode()).is_err());
        assert!(a
            .decode_source(&source.encode().replace(":1:", ":01:"))
            .is_err());
        let mut version = source.clone();
        version.version = 2;
        assert!(a.source(&version).is_err());
        a.release_source(&source).unwrap();
        assert!(a.source(&source).is_err());
        assert!(a.decode_source(&source.encode()).is_err());
    }
    #[test]
    fn frame_and_transport_leases_survive_release_and_close() {
        let d = domain();
        let owner = RasterOwner::new(d.clone()).unwrap();
        let request = owner
            .create_request(
                geometry(),
                RasterProfile::ExperimentalStraightEncodedBytes,
                vec![],
                None,
            )
            .unwrap();
        let session = owner.create_session(&request).unwrap();
        owner.release_request(&request).unwrap();
        let frame = owner.render(&session, None, None).unwrap();
        let view = owner.frame(&frame).unwrap();
        let transport = owner.transport_copy(&frame, None).unwrap();
        let transported = owner.transport(&transport).unwrap();
        assert_eq!(view.bytes(), transported.bytes());
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 32);
        owner.release_frame(&frame).unwrap();
        owner.release_transport(&transport).unwrap();
        owner.close();
        assert!(owner.frame(&frame).is_err());
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 32);
        drop(view);
        drop(transported);
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 0);
    }
    #[test]
    fn close_marks_before_waiting_for_admitted_operation() {
        use std::sync::Arc;
        let owner = Arc::new(RasterOwner::new(domain()).unwrap());
        let guard = owner.entries.lock().unwrap();
        let closing_owner = owner.clone();
        let thread = std::thread::spawn(move || closing_owner.close());
        while !owner.closing.load(Ordering::Acquire) {
            std::thread::yield_now();
        }
        assert!(owner.check_open().is_err());
        drop(guard);
        thread.join().unwrap();
        assert!(owner
            .create_request(
                geometry(),
                RasterProfile::ExperimentalStraightEncodedBytes,
                vec![],
                None
            )
            .is_err());
    }
    #[test]
    fn bounded_table_and_resized_replacement_keep_old_frame() {
        let d = domain();
        let owner = RasterOwner::new(d.clone()).unwrap();
        let mut handles = Vec::new();
        for _ in 0..LIMIT {
            handles.push(owner.ingest_source(1, 1, &[0, 0, 0, 255], None).unwrap());
        }
        assert!(owner.ingest_source(1, 1, &[0, 0, 0, 255], None).is_err());
        owner.release_source(&handles[0]).unwrap();
        assert!(owner.ingest_source(1, 1, &[0, 0, 0, 255], None).is_ok());
        let old_request = owner
            .create_request(
                geometry(),
                RasterProfile::ExperimentalStraightEncodedBytes,
                vec![],
                None,
            )
            .unwrap();
        let session = owner.create_session(&old_request).unwrap();
        let old = owner.render(&session, None, None).unwrap();
        let mut resized = geometry();
        resized.width = 1;
        resized.height = 1;
        resized.stride = 4;
        let replacement = owner
            .create_request(
                resized,
                RasterProfile::ExperimentalStraightEncodedBytes,
                vec![],
                None,
            )
            .unwrap();
        let new = owner.render(&session, Some(&replacement), None).unwrap();
        assert_eq!(owner.frame(&old).unwrap().geometry(), geometry());
        assert_eq!(owner.frame(&new).unwrap().geometry(), resized);
        owner.close();
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 0);
    }
    #[test]
    fn cancellation_and_refusal_leave_session_usable() {
        let d = domain();
        let owner = RasterOwner::new(d.clone()).unwrap();
        let request = owner
            .create_request(
                geometry(),
                RasterProfile::ExperimentalStraightEncodedBytes,
                vec![],
                None,
            )
            .unwrap();
        let session = owner.create_session(&request).unwrap();
        let first = owner.render(&session, None, None).unwrap();
        let before = d.sampler_snapshot().unwrap();
        let token = CancellationToken::new();
        token.cancel();
        assert!(owner
            .render(&session, Some(&request), Some(&token))
            .is_err());
        assert_eq!(d.sampler_snapshot().unwrap(), before);
        assert_eq!(owner.frame(&first).unwrap().bytes(), &[0; 16]);
        let second = owner.render(&session, None, None).unwrap();
        assert_eq!(owner.frame(&second).unwrap().bytes(), &[0; 16]);
        assert!(owner.ingest_source(1, 1, &[0, 0, 0, 0], None).is_err());
        owner.close();
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 0);
    }
}
