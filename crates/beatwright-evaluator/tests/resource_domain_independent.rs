//! Test configured native ownership through its public API alone.
use beatwright_evaluator::{
    CancellationToken, EvaluationError, OwnedKind, OwnedRegistry, ResourceDomain, ResourceLimitsV1,
    ResourceUseV1, RESOURCE_DOMAIN_PROFILE_V1,
};

const PLAN: &[u8] = include_bytes!("fixtures/plan.json");
const BATCH: &[u8] = include_bytes!("fixtures/batch.json");
const EXPECTED: &[u8] = include_bytes!("fixtures/expected.json");

fn limits() -> ResourceLimitsV1 {
    ResourceLimitsV1 {
        plans: 1,
        selections: 1,
        results: 1,
        active_calls: 1,
        plan_wire_bytes: PLAN.len(),
    }
}

#[test]
fn each_zero_dimension_is_rejected_and_diagnostics_name_the_profile() {
    let valid = limits();
    let invalid = [
        ("plans", ResourceLimitsV1 { plans: 0, ..valid }),
        (
            "selections",
            ResourceLimitsV1 {
                selections: 0,
                ..valid
            },
        ),
        (
            "results",
            ResourceLimitsV1 {
                results: 0,
                ..valid
            },
        ),
        (
            "active_calls",
            ResourceLimitsV1 {
                active_calls: 0,
                ..valid
            },
        ),
        (
            "plan_wire_bytes",
            ResourceLimitsV1 {
                plan_wire_bytes: 0,
                ..valid
            },
        ),
    ];
    for (name, policy) in invalid {
        assert_eq!(
            ResourceDomain::new(policy).err(),
            Some(format!("resource limit {name} must be positive"))
        );
    }
    let snapshot = ResourceDomain::new(valid).unwrap().snapshot();
    assert_eq!(RESOURCE_DOMAIN_PROFILE_V1, "beatwright.resource_domain_v1");
    assert_eq!(snapshot.profile, RESOURCE_DOMAIN_PROFILE_V1);
    assert_eq!(snapshot.limits, valid);
    assert_eq!(snapshot.in_use, ResourceUseV1::default());
}

#[test]
fn owners_share_exact_wire_byte_boundary_and_distinct_domains_are_isolated() {
    let policy = ResourceLimitsV1 {
        plans: 3,
        plan_wire_bytes: 2 * PLAN.len(),
        ..limits()
    };
    let shared = ResourceDomain::new(policy).unwrap();
    let a = OwnedRegistry::in_domain(shared.clone()).unwrap();
    let b = OwnedRegistry::in_domain(shared.clone()).unwrap();
    let first = a.load(PLAN).unwrap();
    let mut padded = PLAN.to_vec();
    padded.push(b' ');
    assert_eq!(
        b.load(&padded).unwrap_err(),
        "resource domain limit: plan_wire_bytes"
    );
    b.load(PLAN).unwrap();
    let full = ResourceUseV1 {
        plans: 2,
        plan_wire_bytes: policy.plan_wire_bytes,
        ..Default::default()
    };
    assert_eq!(shared.snapshot().in_use, full);

    let separate = ResourceDomain::new(policy).unwrap();
    let isolated = OwnedRegistry::in_domain(separate.clone()).unwrap();
    isolated.load(&padded).unwrap();
    assert_eq!(separate.snapshot().in_use.plan_wire_bytes, padded.len());
    assert_eq!(shared.snapshot().in_use, full);

    let selection = a.select(&first, &[]).unwrap();
    a.drop_handle(&first, OwnedKind::Plan).unwrap();
    assert_eq!(
        b.load(b" ").unwrap_err(),
        "resource domain limit: plan_wire_bytes"
    );
    a.drop_handle(&selection, OwnedKind::Selection).unwrap();
    drop(b);
    assert_eq!(shared.snapshot().in_use, ResourceUseV1::default());
    assert_eq!(separate.snapshot().in_use.plans, 1);
    drop(isolated);
    assert_eq!(separate.snapshot().in_use, ResourceUseV1::default());
}

#[test]
fn refusals_preserve_precedence_reservations_and_owned_results() {
    let domain = ResourceDomain::new(limits()).unwrap();
    let owner = OwnedRegistry::in_domain(domain.clone()).unwrap();
    let other = OwnedRegistry::in_domain(domain.clone()).unwrap();
    let token = CancellationToken::new();
    let cancelled = CancellationToken::new();
    cancelled.cancel();
    let outputs = ["out".to_owned()];

    assert!(matches!(
        owner.load_with_token(b"{", &token),
        Err(EvaluationError::Request(_))
    ));
    assert_eq!(
        owner.load_with_token(PLAN, &cancelled),
        Err(EvaluationError::Cancelled)
    );
    assert_eq!(domain.snapshot().in_use, ResourceUseV1::default());

    let plan = owner.load(PLAN).unwrap();
    assert_eq!(
        other.load_with_token(PLAN, &cancelled),
        Err(EvaluationError::Request(
            "resource domain limit: plans".into()
        ))
    );
    let loaded = domain.snapshot();
    assert!(owner.select(&plan, &["unknown".into()]).is_err());
    assert_eq!(
        owner.select_with_token(&plan, &outputs, &cancelled),
        Err(EvaluationError::Cancelled)
    );
    assert_eq!(domain.snapshot(), loaded);
    let stale = owner.select(&plan, &outputs).unwrap();
    owner.drop_handle(&stale, OwnedKind::Selection).unwrap();
    let selection = owner.select(&plan, &outputs).unwrap();
    assert_eq!(
        owner.select(&plan, &[]).unwrap_err(),
        "resource domain limit: selections"
    );
    let selected = domain.snapshot();
    assert!(matches!(
        owner.evaluate(&selection, b"{", &token),
        Err(EvaluationError::Request(_))
    ));
    assert_eq!(
        owner.evaluate(&selection, BATCH, &cancelled),
        Err(EvaluationError::Cancelled)
    );
    assert_eq!(domain.snapshot(), selected);

    let r = owner.evaluate(&selection, BATCH, &token).unwrap();
    let full = domain.snapshot();
    for (registry, handle, refusal) in [
        (&owner, &selection, "resource domain limit: results"),
        (&owner, &stale, "stale selection handle"),
        (&owner, &plan, "foreign or wrong-kind handle"),
        (&other, &selection, "foreign or wrong-kind handle"),
    ] {
        assert_eq!(
            registry.evaluate(handle, b"{", &cancelled),
            Err(EvaluationError::Request(refusal.into()))
        );
        assert_eq!(domain.snapshot(), full);
    }
    let copy = owner.read_result(&r).unwrap();
    drop(owner);
    assert_eq!(domain.snapshot().in_use, ResourceUseV1::default());
    drop(other);
    drop(domain);
    assert_eq!(
        serde_json::from_slice::<serde_json::Value>(&copy).unwrap(),
        serde_json::from_slice::<serde_json::Value>(EXPECTED).unwrap()
    );
}
