//! Test ownership using the frozen exact-boundary author fixture.
use beatwright_evaluator::{CancellationToken, EvaluationError, PreparedPlan};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::sync::{Arc, Barrier};

const PLAN: &[u8] = include_bytes!("fixtures/plan.json");
const BATCH: &[u8] = include_bytes!("fixtures/batch.json");

fn names(ids: &[&str]) -> Vec<String> {
    ids.iter().map(|s| s.to_string()).collect()
}
fn batch(ids: &[&str], queries: Value) -> Vec<u8> {
    serde_json::to_vec(&json!({"format":"beatwright.exact_batch","version":1,
        "outputs":ids,"queries":queries}))
    .unwrap()
}
fn local(domain: &str, unit: &str) -> Value {
    json!({"kind":"local","domain":domain,"unit":unit,"time":{"numerator":"0","denominator":"1"},"side":null})
}
fn frozen_queries() -> Value {
    serde_json::from_slice::<Value>(BATCH).unwrap()["queries"].clone()
}
fn eval(selection: &beatwright_evaluator::PreparedSelection, request: &[u8]) -> Value {
    serde_json::from_slice(
        &selection
            .evaluate_batch_json(request, &CancellationToken::new())
            .unwrap(),
    )
    .unwrap()
}

#[test]
fn retained_results_and_shared_selection_survive_plan_drop_and_concurrent_calls() {
    let plan = PreparedPlan::from_json(PLAN).unwrap();
    let selection = Arc::new(plan.select(&names(&["out"])).unwrap());
    let retained = selection
        .evaluate_batch_json(BATCH, &CancellationToken::new())
        .unwrap();
    let before = retained.clone();
    drop(plan);
    let barrier = Arc::new(Barrier::new(5));
    let workers: Vec<_> = (0..4)
        .map(|offset| {
            let selection = selection.clone();
            let barrier = barrier.clone();
            std::thread::spawn(move || {
                let mut queries = frozen_queries().as_array().unwrap().clone();
                queries.rotate_left(offset);
                let request = batch(&["out"], json!(queries));
                barrier.wait();
                for _ in 0..12 {
                    let result = eval(&selection, &request);
                    let baseline: Value =
                        serde_json::from_slice(include_bytes!("fixtures/expected.json")).unwrap();
                    for (index, row) in result["results"].as_array().unwrap().iter().enumerate() {
                        let mut expected =
                            baseline["results"][(index + offset) % queries.len()].clone();
                        expected["query_index"] = json!(index);
                        assert_eq!(*row, expected);
                    }
                }
            })
        })
        .collect();
    barrier.wait();
    for worker in workers {
        worker.join().unwrap();
    }
    assert_eq!(retained, before);
}

#[test]
fn intermediate_roots_keep_order_and_first_affected_root() {
    let plan = PreparedPlan::from_json(PLAN).unwrap();
    for ids in [["point", "out", "read"], ["read", "out", "point"]] {
        let selection = plan.select(&names(&ids)).unwrap();
        let result = eval(&selection, &batch(&ids, frozen_queries()));
        let values = result["results"][0]["values"].as_array().unwrap();
        assert_eq!(
            values
                .iter()
                .map(|v| v["output"].as_str().unwrap())
                .collect::<Vec<_>>(),
            ids
        );
        let failure = &result["results"][9]["failure"];
        assert_eq!(failure["output"], ids[0]);
        assert_eq!(failure["output_index"], 0);
        assert_eq!(failure["signal_id"], "read");
        assert_eq!(failure["cause"][1]["author_id"], "global-value");
    }
    assert!(plan.select(&names(&["out", "out"])).is_err());
    assert!(plan.select(&names(&["missing"])).is_err());
}

#[test]
fn empty_and_independent_roots_still_validate_local_domain_and_unit() {
    let plan = PreparedPlan::from_json(PLAN).unwrap();
    for ids in [vec![], vec!["zero"]] {
        let selection = plan.select(&names(&ids)).unwrap();
        let result = eval(
            &selection,
            &batch(
                &ids,
                json!([
                    local("local", "milliseconds"),
                    local("missing", "milliseconds"),
                    local("local", "quarters")
                ]),
            ),
        );
        assert_eq!(result["results"][0]["status"], "success");
        for index in [1, 2] {
            assert_eq!(
                result["results"][index]["failure"]["category"],
                "query_domain"
            );
            assert!(result["results"][index]["failure"]["output"].is_null());
        }
    }
}

#[test]
fn malformed_request_and_cancelled_call_leave_selection_usable() {
    let selection = PreparedPlan::from_json(PLAN)
        .unwrap()
        .select(&names(&["out"]))
        .unwrap();
    let mut queries = frozen_queries();
    queries[1].as_object_mut().unwrap().remove("side");
    assert!(selection
        .evaluate_batch_json(&batch(&["out"], queries), &CancellationToken::new())
        .is_err());
    let token = CancellationToken::new();
    token.cancel();
    assert_eq!(
        selection.evaluate_batch_json(BATCH, &token),
        Err(EvaluationError::Cancelled)
    );
    assert!(token.is_cancelled());
    let actual = eval(&selection, BATCH);
    let expected: Value = serde_json::from_slice(include_bytes!("fixtures/expected.json")).unwrap();
    assert_eq!(actual, expected);
}

// Add an unused, explicitly local constant to the author and its derived records.
// Keep the original frozen graph intact so the test isolates selection policy.
fn plan_with_local_negative_zero() -> Vec<u8> {
    let mut plan: Value = serde_json::from_slice(PLAN).unwrap();
    plan["clock_profile"] = json!("beatwright.exact_clocks_v1");
    let mut author: Value = serde_json::from_str(plan["author_payload"].as_str().unwrap()).unwrap();
    let mut signal = author["signals"][1].clone();
    signal["id"] = json!("local-zero");
    signal["value"]["value"] = json!(-0.0_f64);
    signal["declared_query"] = json!({"kind":"local","domain":"local"});
    author["signals"].as_array_mut().unwrap().push(signal);
    let mut instruction = plan["instructions"][1].clone();
    instruction["id"] = json!("local-zero");
    instruction["slot"] = json!(6);
    instruction["ordinal"] = json!(6);
    instruction["query"] = json!({"local_domain":"local"});
    instruction["constant"]["bits"] = json!("8000000000000000");
    plan["instructions"]
        .as_array_mut()
        .unwrap()
        .push(instruction);
    let payload = serde_json::to_string(&author).unwrap();
    plan["author_sha256"] = json!(Sha256::digest(payload.as_bytes())
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect::<String>());
    plan["author_payload"] = json!(payload);
    serde_json::to_vec(&plan).unwrap()
}

#[test]
fn mixed_constraints_fail_per_query_and_signed_zero_survives_reuse() {
    let plan = PreparedPlan::from_json(&plan_with_local_negative_zero()).unwrap();
    let ids = ["out", "local-zero"];
    let mixed = plan.select(&names(&ids)).unwrap();
    let result = eval(
        &mixed,
        &batch(
            &ids,
            json!([frozen_queries()[0], local("local", "milliseconds")]),
        ),
    );
    for row in result["results"].as_array().unwrap() {
        assert_eq!(row["failure"]["category"], "query_domain");
        assert!(row.get("values").is_none());
    }
    let independent = plan.select(&names(&["local-zero"])).unwrap();
    for _ in 0..3 {
        let result = eval(
            &independent,
            &batch(&["local-zero"], json!([local("local", "milliseconds")])),
        );
        assert_eq!(
            result["results"][0]["values"][0]["value"]["bits"],
            "8000000000000000"
        );
    }
}

#[test]
fn unused_derived_record_is_validated_before_any_selection() {
    let mut plan: Value = serde_json::from_slice(&plan_with_local_negative_zero()).unwrap();
    plan["instructions"][6]["constant"]["bits"] = json!("0000000000000000");
    assert!(PreparedPlan::from_json(&serde_json::to_vec(&plan).unwrap()).is_err());
}

#[test]
fn cancellation_at_entry_precedes_malformed_request_and_selection_mismatch_is_atomic() {
    let selection = PreparedPlan::from_json(PLAN)
        .unwrap()
        .select(&names(&["out"]))
        .unwrap();
    let cancelled = CancellationToken::new();
    cancelled.cancel();
    assert_eq!(
        selection.evaluate_batch_json(b"not json", &cancelled),
        Err(EvaluationError::Cancelled)
    );
    assert!(matches!(
        selection.evaluate_batch_json(b"not json", &CancellationToken::new()),
        Err(EvaluationError::Request(_))
    ));
    let wrong = batch(&["read"], frozen_queries());
    assert!(
        matches!(selection.evaluate_batch_json(&wrong, &CancellationToken::new()), Err(EvaluationError::Request(ref message)) if message.contains("outputs differ"))
    );
    assert_eq!(eval(&selection, BATCH)["results"][0]["status"], "success");
}
