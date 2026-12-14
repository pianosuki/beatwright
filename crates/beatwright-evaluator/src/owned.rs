//! Experimental process-local foreign ownership. IDs never name an address.
use crate::resources::{Lease, ResourceDomain, ResourceUseV1};
use crate::{CancellationToken, EvaluationError, PreparedPlan, PreparedSelection};
use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::sync::Mutex;

static NEXT_OWNER: AtomicU64 = AtomicU64::new(1);

fn remove_and_release_empty<T>(map: &mut HashMap<u64, T>, key: u64) -> bool {
    let removed = map.remove(&key).is_some();
    if removed && map.is_empty() {
        // Release retained capacity when the lookup table becomes empty.
        *map = HashMap::new();
    }
    removed
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum OwnedKind {
    Plan,
    Selection,
    Result,
}
impl OwnedKind {
    fn tag(self) -> &'static str {
        match self {
            Self::Plan => "p",
            Self::Selection => "s",
            Self::Result => "r",
        }
    }
}

struct Entries {
    next: u64,
    pending_plans: usize,
    pending_selections: usize,
    pending_results: usize,
    plans: HashMap<u64, Arc<ChargedPlan>>,
    selections: HashMap<u64, Arc<ChargedSelection>>,
    results: HashMap<u64, ResultEntry>,
}
struct ChargedPlan {
    prepared: PreparedPlan,
    _lease: Option<Lease>,
}
struct ChargedSelection {
    prepared: PreparedSelection,
    _plan: Arc<ChargedPlan>,
    _lease: Option<Lease>,
}
struct ResultEntry {
    bytes: Vec<u8>,
    _lease: Option<Lease>,
}
impl Entries {
    fn pending(&mut self, kind: OwnedKind) -> &mut usize {
        match kind {
            OwnedKind::Plan => &mut self.pending_plans,
            OwnedKind::Selection => &mut self.pending_selections,
            OwnedKind::Result => &mut self.pending_results,
        }
    }
}

/// One owner represents one foreign registry. Cloned prepared objects keep admitted calls alive.
pub struct OwnedRegistry {
    owner: u64,
    entries: Mutex<Entries>,
    domain: Option<ResourceDomain>,
}
struct Pending<'a> {
    owner: &'a OwnedRegistry,
    kind: OwnedKind,
    active: bool,
}
impl Pending<'_> {
    fn published(&mut self, entries: &mut Entries) {
        *entries.pending(self.kind) -= 1;
        self.active = false;
    }
}
impl Drop for Pending<'_> {
    fn drop(&mut self) {
        if self.active {
            let mut entries = self.owner.entries.lock().unwrap();
            *entries.pending(self.kind) -= 1;
        }
    }
}
impl OwnedRegistry {
    pub fn new() -> Result<Self, String> {
        Self::construct(None)
    }
    pub fn in_domain(domain: ResourceDomain) -> Result<Self, String> {
        Self::construct(Some(domain))
    }
    fn construct(domain: Option<ResourceDomain>) -> Result<Self, String> {
        let owner = NEXT_OWNER
            .try_update(Ordering::AcqRel, Ordering::Acquire, |x| x.checked_add(1))
            .map_err(|_| "owner IDs exhausted".to_string())?;
        Ok(Self {
            owner,
            domain,
            entries: Mutex::new(Entries {
                next: 1,
                pending_plans: 0,
                pending_selections: 0,
                pending_results: 0,
                plans: HashMap::new(),
                selections: HashMap::new(),
                results: HashMap::new(),
            }),
        })
    }
    fn parse(&self, id: &str, kind: OwnedKind) -> Result<u64, String> {
        let mut parts = id.split(':');
        let (Some(owner), Some(tag), Some(seq), None) =
            (parts.next(), parts.next(), parts.next(), parts.next())
        else {
            return Err("invalid handle".into());
        };
        if tag != kind.tag() || owner.parse::<u64>().ok() != Some(self.owner) {
            return Err("foreign or wrong-kind handle".into());
        }
        let n = seq.parse::<u64>().map_err(|_| "invalid handle")?;
        if n == 0 || n.to_string() != seq || self.owner.to_string() != owner {
            return Err("invalid handle".into());
        }
        Ok(n)
    }
    fn reserve(
        entries: &mut Entries,
        owner: u64,
        kind: OwnedKind,
    ) -> Result<(u64, String), String> {
        let id = entries.next;
        entries.next = id.checked_add(1).ok_or("handle IDs exhausted")?;
        *entries.pending(kind) += 1;
        Ok((id, format!("{owner}:{}:{id}", kind.tag())))
    }
    fn reserve_resources(
        &self,
        retained: ResourceUseV1,
    ) -> Result<(Option<Lease>, Option<Lease>), EvaluationError> {
        match &self.domain {
            Some(domain) => {
                let (retained, active) = domain.reserve(
                    retained,
                    ResourceUseV1 {
                        active_calls: 1,
                        ..Default::default()
                    },
                )?;
                Ok((Some(retained), Some(active)))
            }
            None => Ok((None, None)),
        }
    }
    pub fn load(&self, bytes: &[u8]) -> Result<String, String> {
        self.load_with_token(bytes, &CancellationToken::new())
            .map_err(|e| e.to_string())
    }
    pub fn load_with_token(
        &self,
        bytes: &[u8],
        token: &CancellationToken,
    ) -> Result<String, EvaluationError> {
        // Declared first so the call credit outlives pending cleanup and payload drops.
        let _active_call;
        // Reserve before expensive construction. An unsuccessful attempt consumes its ID.
        let (id, handle) = {
            let mut e = self.entries.lock().unwrap();
            if e.plans.len() + e.pending_plans >= 64 {
                return Err("plan admission limit".into());
            }
            Self::reserve(&mut e, self.owner, OwnedKind::Plan)?
        };
        let mut pending = Pending {
            owner: self,
            kind: OwnedKind::Plan,
            active: true,
        };
        let (lease, active) = self.reserve_resources(ResourceUseV1 {
            plans: 1,
            plan_wire_bytes: bytes.len(),
            ..Default::default()
        })?;
        _active_call = active;
        let plan = PreparedPlan::from_json_with_decode_limits(
            bytes,
            token,
            self.domain.as_ref().and_then(ResourceDomain::decode_limits),
        )?;
        let mut e = self.entries.lock().unwrap();
        e.plans.insert(
            id,
            Arc::new(ChargedPlan {
                prepared: plan,
                _lease: lease,
            }),
        );
        pending.published(&mut e);
        Ok(handle)
    }
    pub fn select(&self, plan: &str, outputs: &[String]) -> Result<String, String> {
        self.select_with_token(plan, outputs, &CancellationToken::new())
            .map_err(|e| e.to_string())
    }
    pub fn select_with_token(
        &self,
        plan: &str,
        outputs: &[String],
        token: &CancellationToken,
    ) -> Result<String, EvaluationError> {
        self.select_after_admit(plan, outputs, token, || {})
    }
    fn select_after_admit(
        &self,
        plan: &str,
        outputs: &[String],
        token: &CancellationToken,
        after_admit: impl FnOnce(),
    ) -> Result<String, EvaluationError> {
        let _active_call;
        let (id, handle, plan) = {
            let mut e = self.entries.lock().unwrap();
            let key = self.parse(plan, OwnedKind::Plan)?;
            let plan = e.plans.get(&key).cloned().ok_or("stale plan handle")?;
            if e.selections.len() + e.pending_selections >= 256 {
                return Err("selection admission limit".into());
            }
            let (id, handle) = Self::reserve(&mut e, self.owner, OwnedKind::Selection)?;
            (id, handle, plan)
        };
        let mut pending = Pending {
            owner: self,
            kind: OwnedKind::Selection,
            active: true,
        };
        let (lease, active) = self.reserve_resources(ResourceUseV1 {
            selections: 1,
            ..Default::default()
        })?;
        _active_call = active;
        after_admit();
        let selection = plan.prepared.select_with_token(outputs, token)?;
        let mut e = self.entries.lock().unwrap();
        e.selections.insert(
            id,
            Arc::new(ChargedSelection {
                prepared: selection,
                _plan: plan,
                _lease: lease,
            }),
        );
        pending.published(&mut e);
        Ok(handle)
    }
    pub fn evaluate(
        &self,
        selection: &str,
        bytes: &[u8],
        token: &CancellationToken,
    ) -> Result<String, EvaluationError> {
        self.evaluate_after_admit(selection, bytes, token, || {})
    }
    fn evaluate_after_admit(
        &self,
        selection: &str,
        bytes: &[u8],
        token: &CancellationToken,
        after_admit: impl FnOnce(),
    ) -> Result<String, EvaluationError> {
        let _active_call;
        let (id, handle, selection) = {
            let mut e = self.entries.lock().unwrap();
            let key = self.parse(selection, OwnedKind::Selection)?;
            let selection = e
                .selections
                .get(&key)
                .cloned()
                .ok_or("stale selection handle")?;
            if e.results.len() + e.pending_results >= 1024 {
                return Err("result admission limit".into());
            }
            let (id, handle) = Self::reserve(&mut e, self.owner, OwnedKind::Result)?;
            (id, handle, selection)
        };
        let mut pending = Pending {
            owner: self,
            kind: OwnedKind::Result,
            active: true,
        };
        let (lease, active) = self.reserve_resources(ResourceUseV1 {
            results: 1,
            ..Default::default()
        })?;
        _active_call = active;
        after_admit();
        let result = selection.prepared.evaluate_batch_json_with_decode_limits(
            bytes,
            token,
            self.domain.as_ref().and_then(ResourceDomain::decode_limits),
        )?;
        let mut e = self.entries.lock().unwrap();
        e.results.insert(
            id,
            ResultEntry {
                bytes: result,
                _lease: lease,
            },
        );
        pending.published(&mut e);
        Ok(handle)
    }
    pub fn read_result(&self, result: &str) -> Result<Vec<u8>, String> {
        let e = self.entries.lock().unwrap();
        let key = self.parse(result, OwnedKind::Result)?;
        e.results
            .get(&key)
            .map(|entry| entry.bytes.clone())
            .ok_or("stale result handle".into())
    }
    pub fn drop_handle(&self, id: &str, kind: OwnedKind) -> Result<(), String> {
        let key = self.parse(id, kind)?;
        let mut e = self.entries.lock().unwrap();
        let removed = match kind {
            OwnedKind::Plan => remove_and_release_empty(&mut e.plans, key),
            OwnedKind::Selection => remove_and_release_empty(&mut e.selections, key),
            OwnedKind::Result => remove_and_release_empty(&mut e.results, key),
        };
        if removed {
            Ok(())
        } else {
            Err("stale handle".into())
        }
    }
    pub fn counts(&self) -> (usize, usize, usize) {
        let e = self.entries.lock().unwrap();
        (e.plans.len(), e.selections.len(), e.results.len())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ResourceLimitsV1;
    use std::sync::{mpsc, Arc};
    use std::time::Duration;

    const WAIT: Duration = Duration::from_secs(10);

    fn receive<T>(rx: &mpsc::Receiver<T>, phase: &str) -> T {
        rx.recv_timeout(WAIT)
            .unwrap_or_else(|error| panic!("{phase}: {error}"))
    }

    // Run both actions off the test thread so a lock-order regression times
    // out at a named wait. Join each task only after it reports completion.
    fn while_admitted<T: Send + 'static, U: Send + 'static>(
        phase: &'static str,
        call: impl FnOnce(Box<dyn FnOnce() + Send>) -> T + Send + 'static,
        during: impl FnOnce() -> U + Send + 'static,
    ) -> (T, U) {
        let (reached_tx, reached_rx) = mpsc::channel();
        let (resume_tx, resume_rx) = mpsc::channel();
        let (done_tx, done_rx) = mpsc::channel();
        let worker = std::thread::spawn(move || {
            let value = call(Box::new(move || {
                reached_tx
                    .send(())
                    .unwrap_or_else(|error| panic!("{phase}: announce admission: {error}"));
                receive(&resume_rx, &format!("{phase}: resume admitted call"));
            }));
            let _ = done_tx.send(value);
        });
        receive(&reached_rx, &format!("{phase}: reach admission"));
        let (action_tx, action_rx) = mpsc::channel();
        let action = std::thread::spawn(move || {
            let _ = action_tx.send(during());
        });
        let action_value = receive(&action_rx, &format!("{phase}: competing registry action"));
        resume_tx
            .send(())
            .unwrap_or_else(|error| panic!("{phase}: release admitted call: {error}"));
        let value = receive(&done_rx, &format!("{phase}: complete admitted call"));
        action.join().expect("completed registry action panicked");
        worker.join().expect("completed admitted call panicked");
        (value, action_value)
    }

    const PLAN: &[u8] = include_bytes!("../tests/fixtures/plan.json");
    const BATCH: &[u8] = include_bytes!("../tests/fixtures/batch.json");
    fn limits(plan_bytes: usize) -> ResourceLimitsV1 {
        ResourceLimitsV1 {
            plans: 2,
            selections: 3,
            results: 2,
            active_calls: 1,
            plan_wire_bytes: plan_bytes,
        }
    }
    fn outputs() -> Vec<String> {
        let batch: serde_json::Value = serde_json::from_slice(BATCH).unwrap();
        serde_json::from_value(batch["outputs"].clone()).unwrap()
    }

    #[test]
    fn emptied_owners_release_lookup_backing_and_remain_reusable() {
        let owner = OwnedRegistry::new().unwrap();
        for _ in 0..2 {
            let plans: Vec<_> = (0..16).map(|_| owner.load(PLAN).unwrap()).collect();
            let selections: Vec<_> = plans
                .iter()
                .map(|p| owner.select(p, &outputs()).unwrap())
                .collect();
            let results: Vec<_> = selections
                .iter()
                .map(|s| owner.evaluate(s, BATCH, &CancellationToken::new()).unwrap())
                .collect();
            {
                let e = owner.entries.lock().unwrap();
                assert!(
                    e.plans.capacity() >= 16
                        && e.selections.capacity() >= 16
                        && e.results.capacity() >= 16
                );
            }
            for id in plans {
                owner.drop_handle(&id, OwnedKind::Plan).unwrap();
            }
            for id in selections {
                owner.drop_handle(&id, OwnedKind::Selection).unwrap();
            }
            for id in results {
                owner.drop_handle(&id, OwnedKind::Result).unwrap();
            }
            let e = owner.entries.lock().unwrap();
            assert_eq!(
                (
                    e.plans.capacity(),
                    e.selections.capacity(),
                    e.results.capacity()
                ),
                (0, 0, 0)
            );
        }
    }
    #[test]
    fn shared_domain_tracks_final_plan_and_selection_lifetimes() {
        let domain = ResourceDomain::new(limits(PLAN.len())).unwrap();
        let a = OwnedRegistry::in_domain(domain.clone()).unwrap();
        let b = OwnedRegistry::in_domain(domain.clone()).unwrap();
        let plan = a.load(PLAN).unwrap();
        assert_eq!(domain.snapshot().in_use.plans, 1);
        assert_eq!(domain.snapshot().in_use.plan_wire_bytes, PLAN.len());
        assert_eq!(
            b.load(PLAN).unwrap_err(),
            "resource domain limit: plan_wire_bytes"
        );
        let first = a.select(&plan, &outputs()).unwrap();
        let second = a.select(&plan, &outputs()).unwrap();
        a.drop_handle(&plan, OwnedKind::Plan).unwrap();
        assert_eq!(domain.snapshot().in_use.plans, 1);
        assert_eq!(domain.snapshot().in_use.selections, 2);
        let result = a
            .evaluate(&first, BATCH, &CancellationToken::new())
            .unwrap();
        let copy = a.read_result(&result).unwrap();
        a.drop_handle(&first, OwnedKind::Selection).unwrap();
        a.drop_handle(&second, OwnedKind::Selection).unwrap();
        assert_eq!(domain.snapshot().in_use.plans, 0);
        assert_eq!(domain.snapshot().in_use.plan_wire_bytes, 0);
        assert_eq!(a.read_result(&result).unwrap(), copy);
        let other = b.load(PLAN).unwrap();
        b.drop_handle(&other, OwnedKind::Plan).unwrap();
        a.drop_handle(&result, OwnedKind::Result).unwrap();
        assert_eq!(domain.snapshot().in_use, ResourceUseV1::default());
    }
    #[test]
    fn domain_failure_and_cancelled_preparation_return_all_credits() {
        let domain = ResourceDomain::new(limits(PLAN.len() - 1)).unwrap();
        let owner = OwnedRegistry::in_domain(domain.clone()).unwrap();
        assert_eq!(
            owner.load(PLAN).unwrap_err(),
            "resource domain limit: plan_wire_bytes"
        );
        assert_eq!(owner.entries.lock().unwrap().next, 2);
        assert_eq!(domain.snapshot().in_use, ResourceUseV1::default());
        let domain = ResourceDomain::new(limits(PLAN.len())).unwrap();
        let owner = OwnedRegistry::in_domain(domain.clone()).unwrap();
        let token = CancellationToken::new();
        token.cancel();
        assert_eq!(
            owner.load_with_token(PLAN, &token),
            Err(EvaluationError::Cancelled)
        );
        assert_eq!(domain.snapshot().in_use, ResourceUseV1::default());
        let plan = owner.load(PLAN).unwrap();
        assert_eq!(
            owner.select_with_token(&plan, &outputs(), &token),
            Err(EvaluationError::Cancelled)
        );
        assert_eq!(domain.snapshot().in_use.selections, 0);
        let selection = owner.select(&plan, &outputs()).unwrap();
        assert_eq!(
            owner.evaluate(&selection, BATCH, &token),
            Err(EvaluationError::Cancelled)
        );
        assert_eq!(domain.snapshot().in_use.results, 0);
        assert_eq!(domain.snapshot().in_use.active_calls, 0);
        assert!(owner
            .evaluate(&selection, BATCH, &CancellationToken::new())
            .is_ok());
    }
    #[test]
    fn malformed_operations_release_pending_and_active_charges() {
        let domain = ResourceDomain::new(limits(PLAN.len())).unwrap();
        let owner = OwnedRegistry::in_domain(domain.clone()).unwrap();
        assert!(owner.load(b"{").is_err());
        assert_eq!(domain.snapshot().in_use, ResourceUseV1::default());
        let plan = owner.load(PLAN).unwrap();
        let invalid = vec!["missing-output".to_string()];
        assert!(owner.select(&plan, &invalid).is_err());
        assert_eq!(domain.snapshot().in_use.selections, 0);
        let selection = owner.select(&plan, &outputs()).unwrap();
        assert!(owner
            .evaluate(&selection, b"{", &CancellationToken::new())
            .is_err());
        assert_eq!(domain.snapshot().in_use.results, 0);
        assert_eq!(domain.snapshot().in_use.active_calls, 0);
        assert!(owner
            .evaluate(&selection, BATCH, &CancellationToken::new())
            .is_ok());
    }
    #[test]
    fn active_call_is_shared_across_owners_and_kinds() {
        let domain = ResourceDomain::new(ResourceLimitsV1 {
            plans: 3,
            plan_wire_bytes: PLAN.len() * 3,
            ..limits(PLAN.len() * 3)
        })
        .unwrap();
        let a = Arc::new(OwnedRegistry::in_domain(domain.clone()).unwrap());
        let b = Arc::new(OwnedRegistry::in_domain(domain.clone()).unwrap());
        let plan = a.load(PLAN).unwrap();
        let selection = a.select(&plan, &outputs()).unwrap();
        let b_plan = b.load(PLAN).unwrap();
        let call_owner = a.clone();
        let competing = b.clone();
        let call_selection = selection.clone();
        let check_domain = domain.clone();
        let (result, ()) = while_admitted(
            "domain active call across owners",
            move |pause| {
                call_owner.evaluate_after_admit(
                    &call_selection,
                    BATCH,
                    &CancellationToken::new(),
                    pause,
                )
            },
            move || {
                assert_eq!(check_domain.snapshot().in_use.active_calls, 1);
                assert_eq!(
                    competing.select(&b_plan, &outputs()).unwrap_err(),
                    "resource domain limit: active_calls"
                );
                assert_eq!(
                    competing.load(PLAN).unwrap_err(),
                    "resource domain limit: active_calls"
                );
            },
        );
        let result = result.unwrap();
        assert_eq!(domain.snapshot().in_use.active_calls, 0);
        assert!(!a.read_result(&result).unwrap().is_empty());
    }
    #[test]
    fn admitted_selection_keeps_plan_charge_after_lookup_disposal() {
        let domain = ResourceDomain::new(limits(PLAN.len())).unwrap();
        let owner = Arc::new(OwnedRegistry::in_domain(domain.clone()).unwrap());
        let plan = owner.load(PLAN).unwrap();
        let call_owner = owner.clone();
        let dispose_owner = owner.clone();
        let call_plan = plan.clone();
        let during_domain = domain.clone();
        let (selection, ()) = while_admitted(
            "domain plan survives admitted selection",
            move |pause| {
                call_owner.select_after_admit(
                    &call_plan,
                    &outputs(),
                    &CancellationToken::new(),
                    pause,
                )
            },
            move || {
                dispose_owner.drop_handle(&plan, OwnedKind::Plan).unwrap();
                assert_eq!(during_domain.snapshot().in_use.plans, 1);
                assert_eq!(during_domain.snapshot().in_use.active_calls, 1);
            },
        );
        let selection = selection.unwrap();
        assert_eq!(domain.snapshot().in_use.plan_wire_bytes, PLAN.len());
        let at_release = domain.last_active_release().unwrap();
        assert_eq!(
            (
                at_release.plans,
                at_release.selections,
                at_release.active_calls
            ),
            (1, 1, 1)
        );
        let result = owner
            .evaluate(&selection, BATCH, &CancellationToken::new())
            .unwrap();
        assert!(!owner.read_result(&result).unwrap().is_empty());
        owner.drop_handle(&selection, OwnedKind::Selection).unwrap();
        assert_eq!(domain.snapshot().in_use.plans, 0);
    }
    #[test]
    fn admitted_evaluation_keeps_selection_and_plan_charges_until_completion() {
        let domain = ResourceDomain::new(limits(PLAN.len())).unwrap();
        let owner = Arc::new(OwnedRegistry::in_domain(domain.clone()).unwrap());
        let plan = owner.load(PLAN).unwrap();
        let selection = owner.select(&plan, &outputs()).unwrap();
        let call_owner = owner.clone();
        let dispose_owner = owner.clone();
        let call_selection = selection.clone();
        let during_domain = domain.clone();
        let (result, ()) = while_admitted(
            "domain selection survives admitted evaluation",
            move |pause| {
                call_owner.evaluate_after_admit(
                    &call_selection,
                    BATCH,
                    &CancellationToken::new(),
                    pause,
                )
            },
            move || {
                dispose_owner
                    .drop_handle(&selection, OwnedKind::Selection)
                    .unwrap();
                dispose_owner.drop_handle(&plan, OwnedKind::Plan).unwrap();
                let usage = during_domain.snapshot().in_use;
                assert_eq!(
                    (
                        usage.plans,
                        usage.selections,
                        usage.results,
                        usage.active_calls
                    ),
                    (1, 1, 1, 1)
                );
                assert_eq!(usage.plan_wire_bytes, PLAN.len());
            },
        );
        let result = result.unwrap();
        let usage = domain.snapshot().in_use;
        assert_eq!(
            (
                usage.plans,
                usage.selections,
                usage.results,
                usage.active_calls
            ),
            (0, 0, 1, 0)
        );
        let at_release = domain.last_active_release().unwrap();
        assert_eq!(
            (
                at_release.plans,
                at_release.selections,
                at_release.results,
                at_release.active_calls
            ),
            (0, 0, 1, 1)
        );
        assert!(!owner.read_result(&result).unwrap().is_empty());
        owner.drop_handle(&result, OwnedKind::Result).unwrap();
        assert_eq!(domain.snapshot().in_use, ResourceUseV1::default());
    }
    #[test]
    fn cancelled_admitted_evaluation_cleans_up_before_active_credit() {
        let domain = ResourceDomain::new(limits(PLAN.len())).unwrap();
        let owner = Arc::new(OwnedRegistry::in_domain(domain.clone()).unwrap());
        let plan = owner.load(PLAN).unwrap();
        let selection = owner.select(&plan, &outputs()).unwrap();
        let token = CancellationToken::new();
        token.cancel();
        let call_owner = owner.clone();
        let dispose_owner = owner.clone();
        let call_selection = selection.clone();
        let (result, ()) = while_admitted(
            "cancelled domain evaluation cleanup",
            move |pause| call_owner.evaluate_after_admit(&call_selection, BATCH, &token, pause),
            move || {
                dispose_owner
                    .drop_handle(&selection, OwnedKind::Selection)
                    .unwrap();
                dispose_owner.drop_handle(&plan, OwnedKind::Plan).unwrap();
            },
        );
        assert_eq!(result, Err(EvaluationError::Cancelled));
        assert_eq!(domain.snapshot().in_use, ResourceUseV1::default());
        let at_release = domain.last_active_release().unwrap();
        assert_eq!(
            (
                at_release.plans,
                at_release.selections,
                at_release.results,
                at_release.active_calls
            ),
            (0, 0, 0, 1)
        );
    }
    #[test]
    fn cancelled_preparation_releases_reservations_and_admitted_select_survives_drop() {
        let registry = Arc::new(OwnedRegistry::new().unwrap());
        let cancelled = CancellationToken::new();
        cancelled.cancel();
        assert_eq!(
            registry.load_with_token(PLAN, &cancelled),
            Err(EvaluationError::Cancelled)
        );
        assert_eq!(registry.counts(), (0, 0, 0));
        let plan = registry.load(PLAN).unwrap();
        let batch: serde_json::Value = serde_json::from_slice(BATCH).unwrap();
        let outputs: Vec<String> = serde_json::from_value(batch["outputs"].clone()).unwrap();
        assert_eq!(
            registry.select_with_token(&plan, &outputs, &cancelled),
            Err(EvaluationError::Cancelled)
        );
        assert_eq!(registry.counts(), (1, 0, 0));
        let other = registry.clone();
        let disposer = registry.clone();
        let plan_for_call = plan.clone();
        let (selection, ()) = while_admitted(
            "selection survives plan disposal",
            move |pause| {
                other.select_after_admit(&plan_for_call, &outputs, &CancellationToken::new(), pause)
            },
            move || disposer.drop_handle(&plan, OwnedKind::Plan).unwrap(),
        );
        let selection = selection.unwrap();
        assert_eq!(registry.counts(), (0, 1, 0));
        assert!(!selection.is_empty());
    }
    #[test]
    fn owner_kind_stale_and_retained_result() {
        let a = OwnedRegistry::new().unwrap();
        let b = OwnedRegistry::new().unwrap();
        let p = a.load(PLAN).unwrap();
        let batch: serde_json::Value = serde_json::from_slice(BATCH).unwrap();
        let outputs: Vec<String> = serde_json::from_value(batch["outputs"].clone()).unwrap();
        let s = a.select(&p, &outputs).unwrap();
        assert!(b.select(&p, &outputs).is_err());
        assert!(a.drop_handle(&p, OwnedKind::Result).is_err());
        a.drop_handle(&p, OwnedKind::Plan).unwrap();
        let r = a.evaluate(&s, BATCH, &CancellationToken::new()).unwrap();
        let bytes = a.read_result(&r).unwrap();
        a.drop_handle(&s, OwnedKind::Selection).unwrap();
        assert_eq!(a.read_result(&r).unwrap(), bytes);
        a.drop_handle(&r, OwnedKind::Result).unwrap();
        assert!(a.drop_handle(&r, OwnedKind::Result).is_err());
        assert!(a.read_result(&r).is_err());
        assert!(a.select(&p, &outputs).is_err());
    }
    #[test]
    fn admitted_call_survives_selection_disposal() {
        let registry = Arc::new(OwnedRegistry::new().unwrap());
        let p = registry.load(PLAN).unwrap();
        let batch: serde_json::Value = serde_json::from_slice(BATCH).unwrap();
        let outputs: Vec<String> = serde_json::from_value(batch["outputs"].clone()).unwrap();
        let s = registry.select(&p, &outputs).unwrap();
        let other = registry.clone();
        let disposer = registry.clone();
        let s_for_call = s.clone();
        let (result, ()) = while_admitted(
            "evaluation survives selection disposal",
            move |pause| {
                other.evaluate_after_admit(&s_for_call, BATCH, &CancellationToken::new(), pause)
            },
            move || {
                disposer.drop_handle(&s, OwnedKind::Selection).unwrap();
                disposer.drop_handle(&p, OwnedKind::Plan).unwrap();
            },
        );
        let result = result.unwrap();
        assert!(!registry.read_result(&result).unwrap().is_empty());
        assert_eq!(registry.counts(), (0, 0, 1));
    }
    #[test]
    fn pending_result_holds_admission_slot() {
        let registry = Arc::new(OwnedRegistry::new().unwrap());
        let p = registry.load(PLAN).unwrap();
        let batch: serde_json::Value = serde_json::from_slice(BATCH).unwrap();
        let outputs: Vec<String> = serde_json::from_value(batch["outputs"].clone()).unwrap();
        let s = registry.select(&p, &outputs).unwrap();
        let mut retained = Vec::new();
        for _ in 0..1023 {
            retained.push(
                registry
                    .evaluate(&s, BATCH, &CancellationToken::new())
                    .unwrap(),
            );
        }
        let other = registry.clone();
        let contender = registry.clone();
        let s2 = s.clone();
        let s_for_contender = s.clone();
        let (final_result, ()) = while_admitted(
            "pending result occupies admission slot",
            move |pause| other.evaluate_after_admit(&s2, BATCH, &CancellationToken::new(), pause),
            move || {
                assert_eq!(
                    contender
                        .evaluate(&s_for_contender, BATCH, &CancellationToken::new())
                        .unwrap_err(),
                    EvaluationError::Request("result admission limit".into())
                );
            },
        );
        let final_result = final_result.unwrap();
        registry
            .drop_handle(&retained.pop().unwrap(), OwnedKind::Result)
            .unwrap();
        assert!(registry
            .evaluate(&s, BATCH, &CancellationToken::new())
            .is_ok());
        registry
            .drop_handle(&final_result, OwnedKind::Result)
            .unwrap();
    }
    #[test]
    fn sequence_exhaustion_never_revives_old_handles() {
        let registry = OwnedRegistry::new().unwrap();
        registry.entries.lock().unwrap().next = u64::MAX - 1;
        let last = registry.load(PLAN).unwrap();
        assert!(last.ends_with(&format!(":{}", u64::MAX - 1)));
        assert_eq!(registry.load(PLAN).unwrap_err(), "handle IDs exhausted");
        assert_eq!(registry.counts(), (1, 0, 0));
        registry.drop_handle(&last, OwnedKind::Plan).unwrap();
        assert_eq!(registry.counts(), (0, 0, 0));
        assert!(registry.drop_handle(&last, OwnedKind::Plan).is_err());
    }
}
