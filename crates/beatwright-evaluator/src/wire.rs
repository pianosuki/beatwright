use crate::author::astring;
use crate::runtime::{CancellationToken, EvaluationError, PreparationPhase};
use crate::*;

pub(crate) fn strict_json(bytes: &[u8]) -> Result<Json, String> {
    strict_json_with_token(bytes, None).map_err(|e| e.to_string())
}
pub(crate) fn strict_json_with_token(
    bytes: &[u8],
    poll: Option<(&CancellationToken, PreparationPhase)>,
) -> Result<Json, EvaluationError> {
    strict_json_with_budget(bytes, poll, None)
}
pub(crate) fn strict_json_with_budget(
    bytes: &[u8],
    poll: Option<(&CancellationToken, PreparationPhase)>,
    budget: Option<&crate::decode::DecodeBudget>,
) -> Result<Json, EvaluationError> {
    use serde::de::{DeserializeSeed, MapAccess, SeqAccess, Visitor};
    use std::cell::Cell;
    struct Seed<'a> {
        depth: usize,
        poll: Option<(&'a CancellationToken, PreparationPhase)>,
        cancelled: &'a Cell<bool>,
        budget: Option<&'a crate::decode::DecodeBudget>,
    }
    impl<'de, 'a> DeserializeSeed<'de> for Seed<'a> {
        type Value = Json;
        fn deserialize<D: serde::Deserializer<'de>>(self, d: D) -> Result<Json, D::Error> {
            if self.depth > 64 {
                return Err(serde::de::Error::custom("JSON nesting exceeds 64"));
            }
            struct V<'a> {
                depth: usize,
                poll: Option<(&'a CancellationToken, PreparationPhase)>,
                cancelled: &'a Cell<bool>,
                budget: Option<&'a crate::decode::DecodeBudget>,
            }
            impl V<'_> {
                fn value<E: serde::de::Error>(&self) -> Result<(), E> {
                    self.budget.map_or(Ok(()), |b| b.value().map_err(E::custom))
                }
                fn text<E: serde::de::Error>(&self, bytes: usize) -> Result<(), E> {
                    self.budget
                        .map_or(Ok(()), |b| b.text(bytes).map_err(E::custom))
                }
            }
            impl<'de> Visitor<'de> for V<'_> {
                type Value = Json;
                fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
                    write!(f, "strict JSON")
                }
                fn visit_bool<E: serde::de::Error>(self, v: bool) -> Result<Json, E> {
                    self.value()?;
                    Ok(Json::Bool(v))
                }
                fn visit_i64<E: serde::de::Error>(self, v: i64) -> Result<Json, E> {
                    self.value()?;
                    Ok(json!(v))
                }
                fn visit_u64<E: serde::de::Error>(self, v: u64) -> Result<Json, E> {
                    self.value()?;
                    Ok(json!(v))
                }
                fn visit_f64<E: serde::de::Error>(self, v: f64) -> Result<Json, E> {
                    self.value()?;
                    if v.is_finite() {
                        Ok(json!(v))
                    } else {
                        Err(E::custom("nonfinite number"))
                    }
                }
                fn visit_str<E: serde::de::Error>(self, v: &str) -> Result<Json, E> {
                    self.value()?;
                    self.text(v.len())?;
                    if v.len() > MAX_BYTES {
                        Err(E::custom("text too long"))
                    } else {
                        Ok(json!(v))
                    }
                }
                fn visit_string<E: serde::de::Error>(self, v: String) -> Result<Json, E> {
                    self.visit_str(&v)
                }
                fn visit_none<E: serde::de::Error>(self) -> Result<Json, E> {
                    self.value()?;
                    Ok(Json::Null)
                }
                fn visit_unit<E: serde::de::Error>(self) -> Result<Json, E> {
                    self.value()?;
                    Ok(Json::Null)
                }
                fn visit_some<D: serde::Deserializer<'de>>(self, d: D) -> Result<Json, D::Error> {
                    Seed {
                        depth: self.depth + 1,
                        poll: self.poll,
                        cancelled: self.cancelled,
                        budget: self.budget,
                    }
                    .deserialize(d)
                }
                fn visit_seq<A: SeqAccess<'de>>(self, mut a: A) -> Result<Json, A::Error> {
                    self.value()?;
                    let mut v = Vec::new();
                    loop {
                        if let Some((token, phase)) = self.poll {
                            if token.checkpoint(phase).is_err() {
                                self.cancelled.set(true);
                                return Err(serde::de::Error::custom("cancelled"));
                            }
                        }
                        let Some(x) = a.next_element_seed(Seed {
                            depth: self.depth + 1,
                            poll: self.poll,
                            cancelled: self.cancelled,
                            budget: self.budget,
                        })?
                        else {
                            break;
                        };
                        v.push(x);
                        if v.len() > 100_000 {
                            return Err(serde::de::Error::custom("array too long"));
                        }
                    }
                    Ok(Json::Array(v))
                }
                fn visit_map<A: MapAccess<'de>>(self, mut a: A) -> Result<Json, A::Error> {
                    self.value()?;
                    let mut m = serde_json::Map::new();
                    loop {
                        if let Some((token, phase)) = self.poll {
                            if token.checkpoint(phase).is_err() {
                                self.cancelled.set(true);
                                return Err(serde::de::Error::custom("cancelled"));
                            }
                        }
                        let Some(k) = a.next_key::<String>()? else {
                            break;
                        };
                        self.text(k.len())?;
                        if k.len() > 4096 || m.contains_key(&k) {
                            return Err(serde::de::Error::custom("duplicate or oversized key"));
                        }
                        let v = a.next_value_seed(Seed {
                            depth: self.depth + 1,
                            poll: self.poll,
                            cancelled: self.cancelled,
                            budget: self.budget,
                        })?;
                        m.insert(k, v);
                        if m.len() > 100_000 {
                            return Err(serde::de::Error::custom("object too large"));
                        }
                    }
                    Ok(Json::Object(m))
                }
            }
            d.deserialize_any(V {
                depth: self.depth,
                poll: self.poll,
                cancelled: self.cancelled,
                budget: self.budget,
            })
        }
    }
    if bytes.len() > MAX_BYTES {
        return Err("resource_limit: JSON bytes".into());
    }
    let mut de = serde_json::Deserializer::from_slice(bytes);
    let cancelled = Cell::new(false);
    let v = Seed {
        depth: 0,
        poll,
        cancelled: &cancelled,
        budget,
    }
    .deserialize(&mut de)
    .map_err(|e| {
        if cancelled.get() {
            EvaluationError::Cancelled
        } else {
            EvaluationError::Request(e.to_string())
        }
    })?;
    de.end().map_err(|e| e.to_string())?;
    Ok(v)
}
pub(crate) fn keys(value: &Json, required: &[&str], optional: &[&str]) -> Result<(), String> {
    let obj = value.as_object().ok_or("expected JSON object")?;
    if required.iter().any(|k| !obj.contains_key(*k))
        || obj
            .keys()
            .any(|k| !required.contains(&k.as_str()) && !optional.contains(&k.as_str()))
    {
        return Err("missing or unknown JSON field".into());
    }
    Ok(())
}
pub(crate) fn text_budget(value: &Json, skip_payload: bool) -> Result<(), String> {
    text_budget_with_token(value, skip_payload, None).map_err(|e| e.to_string())
}
pub(crate) fn text_budget_with_token(
    value: &Json,
    skip_payload: bool,
    poll: Option<(&CancellationToken, PreparationPhase)>,
) -> Result<(), EvaluationError> {
    if let Some((token, phase)) = poll {
        token.checkpoint(phase)?;
    }
    match value {
        Json::String(s) => {
            if s.len() > 4096 {
                return Err("resource_limit: text field".into());
            }
        }
        Json::Array(a) => {
            for x in a {
                text_budget_with_token(x, false, poll)?
            }
        }
        Json::Object(m) => {
            for (k, v) in m {
                if k.len() > 4096 {
                    return Err("resource_limit: JSON key".into());
                }
                if !(skip_payload && k == "author_payload") {
                    text_budget_with_token(v, false, poll)?;
                }
            }
        }
        _ => {}
    }
    Ok(())
}
pub(crate) fn framing(plan: &Json, batch: &Json) -> Result<(), String> {
    plan_header(plan)?;
    framing_batch(batch)?;
    plan_records(plan)
}
pub(crate) fn framing_plan_with_token(
    plan: &Json,
    poll: Option<(&CancellationToken, PreparationPhase)>,
) -> Result<(), EvaluationError> {
    if let Some((token, phase)) = poll {
        token.checkpoint(phase)?;
    }
    plan_header(plan)?;
    plan_records_with_token(plan, poll)
}
fn plan_header(plan: &Json) -> Result<(), String> {
    keys(
        plan,
        &[
            "format",
            "version",
            "profile",
            "policy",
            "author_payload",
            "author_sha256",
            "spaces",
            "domains",
            "curves",
            "clocks",
            "bindings",
            "instructions",
            "outputs",
        ],
        &[
            "numerical_profile",
            "clock_profile",
            "tempos",
            "local_clocks",
        ],
    )?;
    if plan
        .get("numerical_profile")
        .is_some_and(|v| !v.is_string())
    {
        return Err("invalid numerical profile field".into());
    }
    if plan.get("clock_profile").is_some_and(|v| !v.is_string()) {
        return Err("invalid clock profile field".into());
    }
    for field in ["tempos", "local_clocks"] {
        if plan
            .get(field)
            .is_some_and(|v| !v.is_array() || v.as_array().is_some_and(Vec::is_empty))
        {
            return Err(format!("invalid conditional {field} table"));
        }
    }
    Ok(())
}
pub(crate) fn framing_batch(batch: &Json) -> Result<(), String> {
    keys(batch, &["format", "version", "outputs", "queries"], &[])?;
    for q in batch
        .get("queries")
        .and_then(Json::as_array)
        .ok_or("invalid query array")?
    {
        match astring(q, "kind")? {
            "global" => keys(q, &["kind", "time", "side"], &[])?,
            "local" => keys(q, &["kind", "domain", "unit", "time", "side"], &[])?,
            _ => return Err("unknown query tag".into()),
        }
        keys(&q["time"], &["numerator", "denominator"], &[])?;
    }
    Ok(())
}
fn plan_records(plan: &Json) -> Result<(), String> {
    plan_records_with_token(plan, None).map_err(|e| e.to_string())
}
fn plan_records_with_token(
    plan: &Json,
    poll: Option<(&CancellationToken, PreparationPhase)>,
) -> Result<(), EvaluationError> {
    for ins in plan
        .get("instructions")
        .and_then(Json::as_array)
        .ok_or("invalid instruction array")?
    {
        if let Some((token, phase)) = poll {
            token.checkpoint(phase)?;
        }
        let op = astring(ins, "op")?;
        let mut required = vec![
            "slot", "id", "ordinal", "op", "type", "query", "operands", "context",
        ];
        match op {
            "constant_v1" => required.push("constant"),
            "binding_read_v1" => required.push("binding"),
            "spatial_v1" => required.extend(["space", "kind"]),
            "scalar_math_v1" => required.push("operator"),
            "affine_components_v1" | "affine_coefficients_v1" => {
                required.extend(["source", "destination"])
            }
            "affine_inverse_v1" => required.push("minimum_rcond"),
            "pack_vec2_v1" | "radians_v1" | "affine_compose_v1" | "affine_mix_v1"
            | "affine_apply_v1" | "color_multiply_v1" => {}
            _ => return Err("unsupported operation tag".into()),
        };
        keys(ins, &required, &[])?;
        keys(
            &ins["type"],
            &["kind", "source", "destination", "color_space"],
            &[],
        )?;
        if !ins["query"].is_null() {
            keys(&ins["query"], &["local_domain"], &[])?;
        }
    }
    for curve in plan
        .get("curves")
        .and_then(Json::as_array)
        .ok_or("invalid curves")?
    {
        if let Some((token, phase)) = poll {
            token.checkpoint(phase)?;
        }
        keys(
            curve,
            &["id", "domain", "default", "steps", "context"],
            &["tweens"],
        )?;
        for step in curve
            .get("steps")
            .and_then(Json::as_array)
            .ok_or("invalid steps")?
        {
            if let Some((token, phase)) = poll {
                token.checkpoint(phase)?;
            }
            keys(step, &["start", "value", "source"], &[])?;
        }
        if let Some(tweens) = curve.get("tweens") {
            for tween in tweens.as_array().ok_or("invalid tweens")? {
                if let Some((token, phase)) = poll {
                    token.checkpoint(phase)?;
                }
                keys(
                    tween,
                    &["start", "end", "from", "to", "ease", "source", "ordinal"],
                    &[],
                )?;
                keys(&tween["start"], &["numerator", "denominator"], &[])?;
                keys(&tween["end"], &["numerator", "denominator"], &[])?;
            }
        }
    }
    Ok(())
}
