//! Test foreign ownership through the public registry entry points.
use beatwright_evaluator::{CancellationToken, EvaluationError, OwnedKind, OwnedRegistry};
use serde_json::Value;
use std::collections::HashSet;
use std::sync::{Arc, Barrier};

const PLAN: &[u8] = include_bytes!("fixtures/plan.json");
const BATCH: &[u8] = include_bytes!("fixtures/batch.json");
const EMPTY_BATCH: &[u8] =
    br#"{"format":"beatwright.exact_batch","version":1,"outputs":[],"queries":[]}"#;

#[test]
fn disposed_and_foreign_names_never_rebind_in_repeated_cycles() {
    let owner = OwnedRegistry::new().unwrap();
    let foreign = OwnedRegistry::new().unwrap();
    let other_plan = foreign.load(PLAN).unwrap();
    let mut retired: Vec<(String, OwnedKind)> = Vec::new();
    let mut seen = HashSet::new();
    for _ in 0..16 {
        let plan = owner.load(PLAN).unwrap();
        let selection = owner.select(&plan, &[]).unwrap();
        let result = owner
            .evaluate(&selection, EMPTY_BATCH, &CancellationToken::new())
            .unwrap();
        for (name, kind) in [
            (&plan, OwnedKind::Plan),
            (&selection, OwnedKind::Selection),
            (&result, OwnedKind::Result),
        ] {
            assert!(seen.insert(name.clone()));
            assert!(foreign.drop_handle(name, kind).is_err());
            for wrong in [OwnedKind::Plan, OwnedKind::Selection, OwnedKind::Result] {
                if wrong != kind {
                    assert!(owner.drop_handle(name, wrong).is_err());
                }
            }
        }
        for (name, kind) in &retired {
            assert!(owner.drop_handle(name, *kind).is_err());
        }
        assert!(owner.select(&other_plan, &[]).is_err());
        for (name, kind) in [
            (plan, OwnedKind::Plan),
            (selection, OwnedKind::Selection),
            (result, OwnedKind::Result),
        ] {
            owner.drop_handle(&name, kind).unwrap();
            retired.push((name, kind));
        }
        assert_eq!(owner.counts(), (0, 0, 0));
    }
    assert_eq!(foreign.counts(), (1, 0, 0));
}

#[test]
fn refusal_and_cancellation_release_result_admission_at_capacity() {
    let registry = OwnedRegistry::new().unwrap();
    let plan = registry.load(PLAN).unwrap();
    let selection = registry.select(&plan, &[]).unwrap();
    let token = CancellationToken::new();
    let mut results = Vec::new();
    while let Ok(handle) = registry.evaluate(&selection, EMPTY_BATCH, &token) {
        results.push(handle);
        assert!(
            results.len() <= 1024,
            "result handle admission exceeded 1024"
        );
    }
    let first = results.remove(0);
    let baseline = registry.read_result(&first).unwrap();
    registry.drop_handle(&first, OwnedKind::Result).unwrap();
    let cancelled = CancellationToken::new();
    cancelled.cancel();
    for _ in 0..4 {
        assert_eq!(
            registry.evaluate(&selection, EMPTY_BATCH, &cancelled),
            Err(EvaluationError::Cancelled)
        );
        assert!(matches!(
            registry.evaluate(&selection, b"{", &token),
            Err(EvaluationError::Request(_))
        ));
    }
    let replacement = registry.evaluate(&selection, EMPTY_BATCH, &token).unwrap();
    assert_ne!(replacement, first);
    assert_eq!(registry.read_result(&replacement).unwrap(), baseline);
    assert!(registry.read_result(&first).is_err());
    registry.drop_handle(&plan, OwnedKind::Plan).unwrap();
    registry
        .drop_handle(&selection, OwnedKind::Selection)
        .unwrap();
    for result in results.into_iter().chain([replacement]) {
        registry.drop_handle(&result, OwnedKind::Result).unwrap();
    }
    assert_eq!(registry.counts(), (0, 0, 0));
}

#[test]
fn concurrent_calls_use_independent_result_handles_and_read_copies() {
    let registry = Arc::new(OwnedRegistry::new().unwrap());
    let plan = registry.load(PLAN).unwrap();
    let selection = registry.select(&plan, &["out".into()]).unwrap();
    registry.drop_handle(&plan, OwnedKind::Plan).unwrap();
    let expected: Value = serde_json::from_slice(include_bytes!("fixtures/expected.json")).unwrap();
    let barrier = Arc::new(Barrier::new(4));
    let workers: Vec<_> = (0..4)
        .map(|offset| {
            let mut request: Value = serde_json::from_slice(BATCH).unwrap();
            request["queries"]
                .as_array_mut()
                .unwrap()
                .rotate_left(offset);
            let bytes = serde_json::to_vec(&request).unwrap();
            let registry = Arc::clone(&registry);
            let barrier = Arc::clone(&barrier);
            let selection = selection.clone();
            std::thread::spawn(move || {
                barrier.wait();
                registry
                    .evaluate(&selection, &bytes, &CancellationToken::new())
                    .unwrap()
            })
        })
        .collect();
    let handles: Vec<_> = workers.into_iter().map(|w| w.join().unwrap()).collect();
    assert_eq!(handles.iter().collect::<HashSet<_>>().len(), 4);
    registry
        .drop_handle(&selection, OwnedKind::Selection)
        .unwrap();
    for (offset, handle) in handles.into_iter().enumerate() {
        let mut first_read = registry.read_result(&handle).unwrap();
        first_read.fill(0);
        let intact = registry.read_result(&handle).unwrap();
        registry.drop_handle(&handle, OwnedKind::Result).unwrap();
        let result: Value = serde_json::from_slice(&intact).unwrap();
        let mut reference = expected.clone();
        let rows = reference["results"].as_array_mut().unwrap();
        rows.rotate_left(offset);
        for (index, row) in rows.iter_mut().enumerate() {
            row["query_index"] = index.into();
        }
        assert_eq!(result, reference);
    }
}
