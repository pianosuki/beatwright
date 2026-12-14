//! Public admission boundaries, measured independently from the strict visitor.
use beatwright_evaluator::{
    CancellationToken, DecodeLimitsV1, OwnedKind, OwnedRegistry, ResourceDomain, ResourceLimitsV1,
    ResourceUseV1, DECODE_PROFILE_V1,
};
use serde_json::Value;

const PLAN: &[u8] = include_bytes!("fixtures/plan.json");
const BATCH: &[u8] = include_bytes!("fixtures/batch.json");
const EXPECTED: &[u8] = include_bytes!("fixtures/expected.json");

fn census(value: &Value) -> (usize, usize) {
    let mut values = 1;
    let mut bytes = 0;
    match value {
        Value::String(s) => bytes += s.len(),
        Value::Array(a) => {
            for v in a {
                let (n, b) = census(v);
                values += n;
                bytes += b;
            }
        }
        Value::Object(m) => {
            for (k, v) in m {
                let (n, b) = census(v);
                values += n;
                bytes += k.len() + b;
            }
        }
        _ => {}
    }
    (values, bytes)
}

fn limits() -> ResourceLimitsV1 {
    ResourceLimitsV1 {
        plans: 2,
        selections: 2,
        results: 2,
        active_calls: 1,
        plan_wire_bytes: PLAN.len() * 2,
    }
}

fn plan_census() -> (usize, usize) {
    let envelope: Value = serde_json::from_slice(PLAN).unwrap();
    let author: Value = serde_json::from_str(envelope["author_payload"].as_str().unwrap()).unwrap();
    let a = census(&envelope);
    let b = census(&author);
    (a.0 + b.0, a.1 + b.1)
}

#[test]
fn envelope_and_embedded_author_share_exact_boundaries() {
    assert_eq!(DECODE_PROFILE_V1, "beatwright.decode_v1");
    let (values, text_bytes) = plan_census();
    for (policy, succeeds, detail) in [
        (DecodeLimitsV1 { values, text_bytes }, true, ""),
        (
            DecodeLimitsV1 {
                values: values - 1,
                text_bytes,
            },
            false,
            "decoded values",
        ),
        (
            DecodeLimitsV1 {
                values,
                text_bytes: text_bytes - 1,
            },
            false,
            "decoded text bytes",
        ),
    ] {
        let domain = ResourceDomain::with_decode_limits(limits(), policy).unwrap();
        assert_eq!(domain.decode_limits(), Some(policy));
        let owner = OwnedRegistry::in_domain(domain.clone()).unwrap();
        match owner.load(PLAN) {
            Ok(plan) => {
                assert!(succeeds);
                owner.drop_handle(&plan, OwnedKind::Plan).unwrap();
            }
            Err(e) => {
                assert!(!succeeds);
                assert!(e.contains(detail), "{e}");
            }
        }
        assert_eq!(owner.counts(), (0, 0, 0));
        assert_eq!(domain.snapshot().in_use, ResourceUseV1::default());
    }
}

#[test]
fn dense_malformed_batch_refuses_then_fresh_budget_allows_retry() {
    let (values, text_bytes) = plan_census();
    let domain =
        ResourceDomain::with_decode_limits(limits(), DecodeLimitsV1 { values, text_bytes })
            .unwrap();
    let owner = OwnedRegistry::in_domain(domain.clone()).unwrap();
    let plan = owner.load(PLAN).unwrap();
    let selection = owner.select(&plan, &["out".into()]).unwrap();
    let baseline = domain.snapshot().in_use;
    // Individually tiny containers collectively exceed the operation's budget.
    let dense = serde_json::to_vec(&vec![vec![Value::Null]; values]).unwrap();
    let error = owner
        .evaluate(&selection, &dense, &CancellationToken::new())
        .unwrap_err();
    assert!(error.to_string().contains("decoded values"));
    assert_eq!(domain.snapshot().in_use, baseline);
    for _ in 0..2 {
        let result = owner
            .evaluate(&selection, BATCH, &CancellationToken::new())
            .unwrap();
        let actual: Value = serde_json::from_slice(&owner.read_result(&result).unwrap()).unwrap();
        let expected: Value = serde_json::from_slice(EXPECTED).unwrap();
        assert_eq!(actual, expected);
        owner.drop_handle(&result, OwnedKind::Result).unwrap();
    }
    owner.drop_handle(&selection, OwnedKind::Selection).unwrap();
    owner.drop_handle(&plan, OwnedKind::Plan).unwrap();
    assert_eq!(domain.snapshot().in_use, ResourceUseV1::default());
}

#[test]
fn zero_limits_refuse_and_legacy_domain_has_no_decode_override() {
    for policy in [
        DecodeLimitsV1 {
            values: 0,
            text_bytes: 1,
        },
        DecodeLimitsV1 {
            values: 1,
            text_bytes: 0,
        },
    ] {
        assert!(ResourceDomain::with_decode_limits(limits(), policy).is_err());
    }
    assert_eq!(ResourceDomain::new(limits()).unwrap().decode_limits(), None);
}
