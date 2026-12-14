//! Experimental sampler ownership with domain accounting, outside the production image path.
use crate::resources::{SamplerLease, SamplerUse};
use crate::{CancellationToken, ResourceDomain};
use std::sync::Arc;

fn cancelled(token: Option<&CancellationToken>) -> Result<(), String> {
    if token.is_some_and(CancellationToken::is_cancelled) {
        Err("cancelled".into())
    } else {
        Ok(())
    }
}

/// A caller-owned reservation for a live parent, pass, or transport buffer.
/// The reservation accounts for declared storage. Allocation and inspection stay with the caller.
pub struct SamplerStorageLease {
    _lease: SamplerLease,
}
impl SamplerStorageLease {
    pub fn reserve(domain: &ResourceDomain, bytes: u64) -> Result<Self, String> {
        Ok(Self {
            _lease: domain.reserve_sampler(SamplerUse { bytes, work: 0 })?,
        })
    }
}

/// Reservation for declared composition scratch bytes and concurrent work units.
pub struct SamplerWorkLease {
    _lease: SamplerLease,
}
impl SamplerWorkLease {
    pub fn reserve(domain: &ResourceDomain, bytes: u64, work: u64) -> Result<Self, String> {
        Ok(Self {
            _lease: domain.reserve_sampler(SamplerUse { bytes, work })?,
        })
    }
}

struct Source {
    bytes: Vec<u8>,
    width: u32,
    height: u32,
    _lease: SamplerLease,
}
/// Clones share the same immutable decoded source and its one retained lease.
#[derive(Clone)]
pub struct SamplerSource(Arc<Source>);
impl SamplerSource {
    /// Transfers an already decoded, tightly packed opaque RGBA buffer into the domain.
    /// Structural admission precedes hashing and opacity scanning.
    pub fn new(
        domain: &ResourceDomain,
        width: u32,
        height: u32,
        bytes: Vec<u8>,
        digest: &str,
        token: Option<&CancellationToken>,
    ) -> Result<Self, String> {
        cancelled(token)?;
        let size = (width as usize)
            .checked_mul(height as usize)
            .and_then(|n| n.checked_mul(4))
            .ok_or("source size overflow")?;
        if width == 0 || height == 0 || size != bytes.len() || bytes.capacity() > 64 * 1024 * 1024 {
            return Err("invalid source size".into());
        }
        let work = size.checked_mul(2).ok_or("source work overflow")?;
        let retained = domain.reserve_sampler(SamplerUse {
            bytes: bytes.capacity() as u64,
            work: 0,
        })?;
        let _active = domain.reserve_sampler(SamplerUse {
            bytes: 0,
            work: work as u64,
        })?;
        if digest.len() != 64
            || !digest
                .bytes()
                .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
            || crate::digest(&bytes) != digest
        {
            return Err("source digest mismatch".into());
        }
        if bytes.chunks_exact(4).any(|p| p[3] != 255) {
            return Err("source must be opaque".into());
        }
        cancelled(token)?;
        Ok(Self(Arc::new(Source {
            bytes,
            width,
            height,
            _lease: retained,
        })))
    }
}

struct ResultInner {
    bytes: Vec<u8>,
    _lease: SamplerLease,
    _excess_capacity: SamplerLease,
}
/// Immutable pixels retain their resource lease even after a session replaces its latest result.
#[derive(Clone)]
pub struct SamplerResult(Arc<ResultInner>);
impl SamplerResult {
    pub fn bytes(&self) -> &[u8] {
        &self.0.bytes
    }
}

pub struct SamplerSession {
    domain: ResourceDomain,
    source: SamplerSource,
    latest: Option<SamplerResult>,
}
impl SamplerSession {
    pub fn new(domain: ResourceDomain, source: SamplerSource) -> Result<Self, String> {
        // Reject cross-domain sources so each budget accounts only for its own bytes.
        if !source.0._lease.belongs_to(&domain) {
            return Err("source belongs to another resource domain".into());
        }
        Ok(Self {
            domain,
            source,
            latest: None,
        })
    }
    pub fn latest(&self) -> Option<SamplerResult> {
        self.latest.clone()
    }
    /// Parent/pass and transport copies must have separate live storage leases.
    /// Previous results remain live during admission, sampling, and publication.
    pub fn sample(
        &mut self,
        metadata: &[u8],
        token: Option<&CancellationToken>,
    ) -> Result<SamplerResult, String> {
        self.sample_with_hook(metadata, token, || {})
    }
    fn sample_with_hook(
        &mut self,
        metadata: &[u8],
        token: Option<&CancellationToken>,
        hook: impl FnOnce(),
    ) -> Result<SamplerResult, String> {
        cancelled(token)?;
        if metadata.len() > 16_384 {
            return Err("descriptor too large".into());
        }
        let _preflight = self.domain.reserve_sampler(SamplerUse {
            bytes: metadata.len() as u64,
            work: metadata.len() as u64,
        })?;
        let (output, work) = crate::image_sampler::session_cost(
            metadata,
            self.source.0.bytes.len(),
            self.source.0.width,
            self.source.0.height,
        )?;
        let retained = self.domain.reserve_sampler(SamplerUse {
            bytes: output as u64,
            work: 0,
        })?;
        let _active = self.domain.reserve_sampler(SamplerUse {
            bytes: 0,
            work: work.checked_sub(metadata.len()).ok_or("work underflow")? as u64,
        })?;
        let bytes =
            crate::diagnostic_image_sample_cancellable(metadata, &self.source.0.bytes, token)?;
        let excess = bytes
            .capacity()
            .checked_sub(output)
            .ok_or("output capacity below length")?;
        let excess_lease = self.domain.reserve_sampler(SamplerUse {
            bytes: excess as u64,
            work: 0,
        })?;
        let result = SamplerResult(Arc::new(ResultInner {
            bytes,
            _lease: retained,
            _excess_capacity: excess_lease,
        }));
        hook();
        cancelled(token)?;
        self.latest = Some(result.clone());
        Ok(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{ResourceLimitsV1, SamplerLimits};
    use serde_json::json;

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
    fn descriptor(source: &[u8], width: u32, height: u32) -> Vec<u8> {
        serde_json::to_vec(&json!({"source_width":width,"source_height":height,"source_sha256":crate::digest(source),"color_space":"srgb-encoded","alpha":"opaque","transform":[1,0,0,1,0,0],"opacity":1,"destination":{"x":0,"y":0,"width":1,"height":1,"stride":4},"limits":{"max_bytes":100000,"max_work":100000}})).unwrap()
    }
    #[test]
    fn leases_hold_overlap_failure_retry_and_drop() {
        let source_bytes = vec![10, 20, 30, 255];
        let metadata = descriptor(&source_bytes, 1, 1);
        let domain = domain((source_bytes.len() + metadata.len() + 8) as u64, 100000);
        let digest = crate::digest(&source_bytes);
        let source =
            SamplerSource::new(&domain, 1, 1, source_bytes.clone(), &digest, None).unwrap();
        let mut session = SamplerSession::new(domain.clone(), source.clone()).unwrap();
        let first = session.sample(&metadata, None).unwrap();
        assert_eq!(first.bytes(), source_bytes);
        let external = SamplerStorageLease::reserve(&domain, 1).unwrap();
        assert!(session.sample(&metadata, None).is_err());
        assert_eq!(session.latest().unwrap().bytes(), first.bytes());
        drop(external);
        let second = session.sample(&metadata, None).unwrap();
        assert_eq!(domain.sampler_snapshot().unwrap().bytes, 12);
        drop(first);
        assert_eq!(domain.sampler_snapshot().unwrap().bytes, 8);
        drop(session);
        drop(source);
        assert_eq!(domain.sampler_snapshot().unwrap().bytes, 4);
        drop(second);
        assert_eq!(domain.sampler_snapshot().unwrap(), SamplerUse::default());
    }
    #[test]
    fn source_identity_work_limits_and_failed_calls_are_enforced() {
        let bytes = vec![1, 2, 3, 255];
        let digest = crate::digest(&bytes);
        let domain = domain(10000, 10000);
        let other = super::tests::domain(10000, 10000);
        let source = SamplerSource::new(&domain, 1, 1, bytes.clone(), &digest, None).unwrap();
        assert!(SamplerSession::new(other, source.clone()).is_err());
        let mut session = SamplerSession::new(domain.clone(), source).unwrap();
        let metadata = descriptor(&bytes, 1, 1);
        let first = session.sample(&metadata, None).unwrap();
        let mut wrong = descriptor(&bytes, 1, 1);
        wrong[0] = b'!';
        assert!(session.sample(&wrong, None).is_err());
        assert_eq!(session.latest().unwrap().bytes(), first.bytes());
        let at_publish = CancellationToken::default();
        assert!(session
            .sample_with_hook(&metadata, Some(&at_publish), || at_publish.cancel())
            .is_err());
        assert_eq!(session.latest().unwrap().bytes(), first.bytes());
        assert_eq!(domain.sampler_snapshot().unwrap().work, 0);
        let token = CancellationToken::default();
        token.cancel();
        assert!(session.sample(&metadata, Some(&token)).is_err());
        assert_eq!(session.latest().unwrap().bytes(), first.bytes());
        let narrow = super::tests::domain(10000, 7);
        assert!(SamplerSource::new(&narrow, 1, 1, bytes, &digest, None).is_err());
        assert_eq!(narrow.sampler_snapshot().unwrap(), SamplerUse::default());
    }
    #[test]
    fn different_size_resize_overlaps_and_dimension_mismatch_preserves_result() {
        let bytes = vec![1, 2, 3, 255, 4, 5, 6, 255];
        let digest = crate::digest(&bytes);
        let old_descriptor = descriptor(&bytes, 2, 1);
        let mut resized: serde_json::Value = serde_json::from_slice(&old_descriptor).unwrap();
        resized["destination"]["width"] = json!(2);
        resized["destination"]["stride"] = json!(8);
        let new_descriptor = serde_json::to_vec(&resized).unwrap();
        let domain = domain((bytes.len() + 4 + 8 + new_descriptor.len()) as u64, 10000);
        let source = SamplerSource::new(&domain, 2, 1, bytes.clone(), &digest, None).unwrap();
        let mut session = SamplerSession::new(domain.clone(), source).unwrap();
        let old = session.sample(&old_descriptor, None).unwrap();
        assert_eq!(old.bytes().len(), 4);
        let extra = SamplerStorageLease::reserve(&domain, 1).unwrap();
        let before = domain.sampler_snapshot().unwrap();
        assert!(session.sample(&new_descriptor, None).is_err());
        assert_eq!(domain.sampler_snapshot().unwrap(), before);
        assert_eq!(session.latest().unwrap().bytes(), old.bytes());
        drop(extra);
        let new = session.sample(&new_descriptor, None).unwrap();
        assert_eq!(new.bytes().len(), 8);
        assert_eq!(
            domain.sampler_snapshot().unwrap(),
            SamplerUse { bytes: 20, work: 0 }
        );
        resized["source_width"] = json!(1);
        resized["source_height"] = json!(2);
        let wrong = serde_json::to_vec(&resized).unwrap();
        let before = domain.sampler_snapshot().unwrap();
        assert!(session.sample(&wrong, None).is_err());
        assert_eq!(domain.sampler_snapshot().unwrap(), before);
        assert_eq!(session.latest().unwrap().bytes(), new.bytes());
    }
    #[test]
    fn source_capacity_is_admitted_and_shared() {
        let mut bytes = Vec::with_capacity(1024 * 1024);
        bytes.extend_from_slice(&[1, 2, 3, 255]);
        let capacity = bytes.capacity() as u64;
        let digest = crate::digest(&bytes);
        let small = domain(capacity - 1, 100);
        // Preserve the original allocation when testing rejection.
        assert!(SamplerSource::new(&small, 1, 1, bytes, &digest, None).is_err());
        assert_eq!(small.sampler_snapshot().unwrap(), SamplerUse::default());
        let mut bytes = Vec::with_capacity(1024 * 1024);
        bytes.extend_from_slice(&[1, 2, 3, 255]);
        let capacity = bytes.capacity() as u64;
        let domain = domain(capacity, 100);
        let source = SamplerSource::new(&domain, 1, 1, bytes, &digest, None).unwrap();
        let copy = source.clone();
        assert_eq!(
            domain.sampler_snapshot().unwrap(),
            SamplerUse {
                bytes: capacity,
                work: 0
            }
        );
        drop(source);
        assert_eq!(domain.sampler_snapshot().unwrap().bytes, capacity);
        drop(copy);
        assert_eq!(domain.sampler_snapshot().unwrap(), SamplerUse::default());
    }
    #[test]
    fn descriptor_is_leased_before_parse_and_restored_after_failures() {
        let bytes = vec![1, 2, 3, 255];
        let digest = crate::digest(&bytes);
        let malformed = b"{invalid descriptor";
        let domain = domain(4 + malformed.len() as u64, 1000);
        let source = SamplerSource::new(&domain, 1, 1, bytes, &digest, None).unwrap();
        let mut session = SamplerSession::new(domain.clone(), source).unwrap();
        let other_domain = domain.clone();
        let (ready_tx, ready_rx) = std::sync::mpsc::channel();
        let (release_tx, release_rx) = std::sync::mpsc::channel();
        let holder = std::thread::spawn(move || {
            let _held = SamplerStorageLease::reserve(&other_domain, 1).unwrap();
            ready_tx.send(()).unwrap();
            release_rx.recv().unwrap();
        });
        ready_rx.recv().unwrap();
        let before = domain.sampler_snapshot().unwrap();
        assert_eq!(
            session.sample(malformed, None).err().as_deref(),
            Some("sampler resource domain limit: bytes")
        );
        assert_eq!(domain.sampler_snapshot().unwrap(), before);
        release_tx.send(()).unwrap();
        holder.join().unwrap();
        let before = domain.sampler_snapshot().unwrap();
        assert!(session.sample(malformed, None).is_err());
        assert_eq!(domain.sampler_snapshot().unwrap(), before);
        let held_work = SamplerWorkLease::reserve(&domain, 0, 1000).unwrap();
        let before = domain.sampler_snapshot().unwrap();
        assert_eq!(
            session.sample(malformed, None).err().as_deref(),
            Some("sampler resource domain limit: work")
        );
        assert_eq!(domain.sampler_snapshot().unwrap(), before);
        drop(held_work);
        assert_eq!(
            domain.sampler_snapshot().unwrap(),
            SamplerUse { bytes: 4, work: 0 }
        );
    }
}
