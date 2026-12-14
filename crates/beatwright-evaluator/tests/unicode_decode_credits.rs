//! The outer author string and its decoded inner identifiers occupy distinct budgets.
use beatwright_evaluator::{
    DecodeLimitsV1, OwnedKind, OwnedRegistry, ResourceDomain, ResourceLimitsV1, ResourceUseV1,
};
use serde_json::Value;
use sha2::{Digest, Sha256};

fn envelope(author_id: &str) -> Vec<u8> {
    let mut plan: Value = serde_json::from_slice(include_bytes!("fixtures/plan.json")).unwrap();
    let payload = plan["author_payload"]
        .as_str()
        .unwrap()
        .replace("exact-boundary", author_id);
    plan["author_sha256"] = Value::String(
        Sha256::digest(payload.as_bytes())
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect::<String>(),
    );
    plan["author_payload"] = Value::String(payload);
    serde_json::to_vec(&plan).unwrap()
}

fn fits(plan: &[u8], text_bytes: usize) -> bool {
    let domain = ResourceDomain::with_decode_limits(
        ResourceLimitsV1 {
            plans: 1,
            selections: 1,
            results: 1,
            active_calls: 1,
            plan_wire_bytes: plan.len(),
        },
        DecodeLimitsV1 {
            text_bytes,
            values: usize::MAX,
        },
    )
    .unwrap();
    let owner = OwnedRegistry::in_domain(domain.clone()).unwrap();
    let accepted = match owner.load(plan) {
        Ok(handle) => {
            owner.drop_handle(&handle, OwnedKind::Plan).unwrap();
            true
        }
        Err(error) => {
            assert!(error.contains("decoded text bytes"), "{error}");
            false
        }
    };
    assert_eq!(domain.snapshot().in_use, ResourceUseV1::default());
    accepted
}

#[test]
fn escaped_inner_astral_scalar_and_literal_have_predictable_credit_difference() {
    let ascii = envelope("a");
    let mut lower = 1;
    let mut upper = ascii.len() * 2;
    assert!(fits(&ascii, upper));
    while lower < upper {
        let middle = lower + (upper - lower) / 2;
        if fits(&ascii, middle) {
            upper = middle;
        } else {
            lower = middle + 1;
        }
    }

    // Both forms decode to four UTF-8 bytes inside. The envelope contains either
    // the four literal bytes or the twelve ASCII bytes of the surrogate escapes.
    for (source, outer_growth) in [("🎵", 3), (r"\ud83c\udfb5", 11)] {
        let plan = envelope(source);
        let expected = lower + outer_growth + 3;
        assert!(!fits(&plan, expected - 1));
        assert!(fits(&plan, expected));
    }
}
