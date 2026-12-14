use crate::runtime::{CancellationToken, EvaluationError, PreparationPhase};
use crate::wire::{keys, strict_json_with_budget, text_budget_with_token};
use crate::*;

pub(crate) fn validate(plan: &Plan) -> Result<ClockPreparation, String> {
    validate_with_token(plan, &CancellationToken::new()).map_err(|e| e.to_string())
}
pub(crate) fn validate_with_token(
    plan: &Plan,
    token: &CancellationToken,
) -> Result<ClockPreparation, EvaluationError> {
    validate_with_budget(plan, token, None)
}
pub(crate) fn validate_with_budget(
    plan: &Plan,
    token: &CancellationToken,
    budget: Option<&crate::decode::DecodeBudget>,
) -> Result<ClockPreparation, EvaluationError> {
    token.checkpoint(PreparationPhase::DerivedValidation)?;
    if plan.format != "beatwright.exact_fixture"
        || plan.version != 1
        || plan.profile != "beatwright.signals_v1"
        || plan.policy != Policy::fixed()
    {
        return Err("unsupported plan format, profile or policy".into());
    }
    let has_components = plan
        .instructions
        .iter()
        .any(|x| x.op == "affine_components_v1");
    if (has_components && plan.numerical_profile.as_deref() != Some("beatwright.libm_0_2_16_v1"))
        || (!has_components && plan.numerical_profile.is_some())
    {
        return Err("invalid numerical profile for component operations".into());
    }
    let has_clock_features = !plan.tempos.is_empty()
        || !plan.local_clocks.is_empty()
        || plan.domains.iter().any(|d| d.unit == "quarters")
        || plan.bindings.iter().any(|b| b.kind.is_some())
        || plan
            .instructions
            .iter()
            .any(|i| i.query.as_ref().is_some_and(|q| q.local_domain.is_some()));
    if (has_clock_features && plan.clock_profile.as_deref() != Some("beatwright.exact_clocks_v1"))
        || (!has_clock_features && plan.clock_profile.is_some())
    {
        return Err("invalid clock profile".into());
    }
    if digest(plan.author_payload.as_bytes()) != plan.author_sha256 {
        return Err("author SHA-256 mismatch".into());
    }
    let author: Json = strict_json_with_budget(
        plan.author_payload.as_bytes(),
        Some((token, PreparationPhase::AuthorValidation)),
        budget,
    )?;
    text_budget_with_token(
        &author,
        false,
        Some((token, PreparationPhase::AuthorValidation)),
    )?;
    if author.get("schema") != Some(&json!("beatwright.evaluation_program"))
        || author.get("schema_version") != Some(&json!(1))
        || author.get("semantic_profile") != Some(&json!("beatwright.signals_v1"))
    {
        return Err("unsupported author payload".into());
    }
    for (name, limit, count) in [
        ("spaces", 10_000, plan.spaces.len()),
        ("domains", 10_000, plan.domains.len()),
        ("curves", plan.policy.max_curves, plan.curves.len()),
        ("clocks", plan.policy.max_clocks, plan.clocks.len()),
        ("local clocks", 10_000, plan.local_clocks.len()),
        ("tempos", 10_000, plan.tempos.len()),
        ("bindings", plan.policy.max_bindings, plan.bindings.len()),
        (
            "instructions",
            plan.policy.max_instructions,
            plan.instructions.len(),
        ),
        ("outputs", plan.policy.max_outputs, plan.outputs.len()),
    ] {
        if count > limit {
            return Err(format!("resource_limit: {name}").into());
        }
    }
    unique(plan.spaces.iter(), "space")?;
    unique(plan.domains.iter().map(|x| &x.id), "domain")?;
    unique(plan.curves.iter().map(|x| &x.id), "curve")?;
    unique(plan.clocks.iter().map(|x| &x.id), "clock")?;
    unique(plan.local_clocks.iter().map(|x| &x.id), "local clock")?;
    unique(plan.tempos.iter().map(|x| &x.id), "tempo")?;
    unique(plan.bindings.iter().map(|x| &x.id), "binding")?;
    unique(plan.instructions.iter().map(|x| &x.id), "instruction")?;
    unique(plan.outputs.iter().map(|x| &x.id), "output")?;
    let spaces: HashSet<_> = plan.spaces.iter().cloned().collect();
    let domains: HashSet<_> = plan.domains.iter().map(|x| x.id.clone()).collect();
    for d in &plan.domains {
        token.checkpoint(PreparationPhase::DerivedValidation)?;
        if !matches!(d.unit.as_str(), "milliseconds" | "quarters") {
            return Err("unsupported domain unit".into());
        }
    }
    let mut steps = 0usize;
    for curve in &plan.curves {
        token.checkpoint(PreparationPhase::DerivedValidation)?;
        context(&curve.context)?;
        let default = curve.default.decode(&spaces)?;
        if !domains.contains(&curve.domain)
            || !matches!(default.kind().0, "scalar" | "vec2" | "angle" | "color")
        {
            return Err("unsupported curve type or domain".into());
        }
        let mut last: Option<R> = None;
        for step in &curve.steps {
            token.checkpoint(PreparationPhase::DerivedValidation)?;
            steps += 1;
            let t = step.start.parse()?;
            let value = step.value.decode(&spaces)?;
            if last.as_ref().is_some_and(|x| x >= &t)
                || value.kind().0 != default.kind().0
                || value.color_space() != default.color_space()
            {
                return Err(format!("invalid {} step", default.kind().0).into());
            }
            last = Some(t);
        }
        let mut last_tween: Option<R> = None;
        let mut writers: Vec<(R, Option<R>)> = curve
            .steps
            .iter()
            .map(|s| {
                token.checkpoint(PreparationPhase::DerivedValidation)?;
                Ok((s.start.parse()?, None))
            })
            .collect::<Result<_, EvaluationError>>()?;
        for tween in &curve.tweens {
            token.checkpoint(PreparationPhase::DerivedValidation)?;
            steps += 1;
            let start = tween.start.parse()?;
            let end = tween.end.parse()?;
            let from = tween.from_value.decode(&spaces)?;
            let to = tween.to.decode(&spaces)?;
            if end <= start
                || last_tween.as_ref().is_some_and(|x| x >= &start)
                || from.kind().0 != default.kind().0
                || to.kind().0 != default.kind().0
                || from.color_space() != default.color_space()
                || to.color_space() != default.color_space()
                || crate::runtime::Ease::parse(&tween.ease).is_err()
            {
                return Err(format!("invalid {} tween", default.kind().0).into());
            }
            if let Some(source) = &tween.source {
                span(source, true)?;
            }
            writers.push((start.clone(), Some(end)));
            last_tween = Some(start);
        }
        writers.sort_by(|a, b| a.0.cmp(&b.0));
        for pair in writers.windows(2) {
            token.checkpoint(PreparationPhase::DerivedValidation)?;
            if pair[0].0 == pair[1].0 || pair[0].1.as_ref().is_some_and(|end| end > &pair[1].0) {
                return Err("conflicting curve writers".into());
            }
        }
    }
    if steps > plan.policy.max_steps {
        return Err("resource_limit: steps".into());
    }
    for clock in &plan.clocks {
        token.checkpoint(PreparationPhase::DerivedValidation)?;
        context(&clock.context)?;
        if !domains.contains(&clock.source_domain)
            || !domains.contains(&clock.destination_domain)
            || clock.source_domain == clock.destination_domain
        {
            return Err("invalid clock domains".into());
        }
        side(&clock.start_side)?;
        side(&clock.end_side)?;
        let start = clock.start_ms.parse()?;
        let end = clock.end_ms.parse()?;
        let duration = clock.duration.parse()?;
        let pos = clock.source_start.parse()?;
        let rate = clock.source_rate.parse()?;
        let extent = clock.source_extent.parse()?;
        if duration <= R::zero()
            || end <= start
            || (clock.unit.is_none() && checked(end.clone() - start.clone())? != duration)
            || rate.is_zero()
            || extent <= R::zero()
        {
            return Err("invalid resolved clock".into());
        }
        let last = checked(pos.clone() + checked(duration * rate)?)?;
        if pos < R::zero() || pos > extent || last < R::zero() || last > extent {
            return Err("resolved clock outside source extent".into());
        }
    }
    for clock in &plan.local_clocks {
        token.checkpoint(PreparationPhase::DerivedValidation)?;
        context(&clock.context)?;
        side(&clock.start_side)?;
        side(&clock.end_side)?;
        if !domains.contains(&clock.source_domain)
            || !domains.contains(&clock.destination_domain)
            || clock.source_domain == clock.destination_domain
            || !matches!(clock.unit.as_str(), "milliseconds" | "quarters")
        {
            return Err("invalid local clock domains".into());
        }
        let duration = clock.duration.parse()?;
        let pos = clock.source_start.parse()?;
        let rate = clock.source_rate.parse()?;
        let extent = clock.source_extent.parse()?;
        if duration <= R::zero() || rate.is_zero() || extent <= R::zero() {
            return Err("invalid resolved local clock".into());
        }
        let last = checked(pos.clone() + checked(duration * rate)?)?;
        if pos < R::zero() || pos > extent || last < R::zero() || last > extent {
            return Err("resolved local clock outside source extent".into());
        }
    }
    let curves: HashMap<_, _> = plan.curves.iter().map(|x| (&x.id, x)).collect();
    let clocks: HashMap<_, _> = plan.clocks.iter().map(|x| (&x.id, x)).collect();
    let local_clocks: HashMap<_, _> = plan.local_clocks.iter().map(|x| (&x.id, x)).collect();
    for binding in &plan.bindings {
        token.checkpoint(PreparationPhase::DerivedValidation)?;
        context(&binding.context)?;
        let curve = curves.get(&binding.curve).ok_or("unknown binding curve")?;
        let source = if binding.kind.as_deref() == Some("local_v1") {
            if binding.clock.is_some() {
                return Err("local binding has placement".into());
            }
            &local_clocks
                .get(binding.view.as_ref().ok_or("missing binding view")?)
                .ok_or("unknown binding view")?
                .source_domain
        } else if binding.kind.is_none() {
            if binding.view.is_some() {
                return Err("placed binding has view".into());
            }
            &clocks
                .get(binding.clock.as_ref().ok_or("missing binding clock")?)
                .ok_or("unknown binding clock")?
                .source_domain
        } else {
            return Err("unsupported binding kind".into());
        };
        if curve.domain != *source {
            return Err("binding clock/curve domain mismatch".into());
        }
    }
    let bindings: HashSet<_> = plan.bindings.iter().map(|x| x.id.as_str()).collect();
    let binding_lookup: HashMap<_, _> = plan.bindings.iter().map(|b| (b.id.as_str(), b)).collect();
    for (i, ins) in plan.instructions.iter().enumerate() {
        token.checkpoint(PreparationPhase::DerivedValidation)?;
        context(&ins.context)?;
        if ins.slot != i {
            return Err("invalid instruction slot or query domain".into());
        }
        for op in &ins.operands {
            token.checkpoint(PreparationPhase::DerivedValidation)?;
            if op.slot >= i {
                return Err("operand must point to earlier slot".into());
            }
        }
        let addresses: Vec<_> = ins.operands.iter().map(|x| x.address.as_str()).collect();
        match ins.op.as_str() {
            "constant_v1"
                if addresses.is_empty()
                    && ins.constant.is_some()
                    && ins.binding.is_none()
                    && ins.space.is_none()
                    && ins.kind.is_none() =>
            {
                ins.constant.as_ref().unwrap().decode(&spaces)?;
            }
            "binding_read_v1"
                if addresses.is_empty()
                    && ins.constant.is_none()
                    && ins
                        .binding
                        .as_ref()
                        .is_some_and(|x| bindings.contains(x.as_str()))
                    && ins.query.is_some() => {}
            "pack_vec2_v1"
                if addresses == ["x", "y"] && ins.constant.is_none() && ins.binding.is_none() => {}
            "scalar_math_v1"
                if addresses == ["left", "right"]
                    && matches!(
                        ins.operator.as_deref(),
                        Some("add" | "subtract" | "multiply" | "divide")
                    ) => {}
            "color_multiply_v1"
                if addresses == ["left", "right"]
                    && ins.operator.is_none()
                    && ins.constant.is_none()
                    && ins.binding.is_none()
                    && ins.space.is_none()
                    && ins.kind.is_none()
                    && ins.source.is_none()
                    && ins.destination.is_none()
                    && ins.minimum_rcond.is_none() => {}
            "radians_v1" if addresses == ["value"] => {}
            "spatial_v1"
                if addresses == ["value"]
                    && matches!(ins.kind.as_deref(), Some("point" | "vector"))
                    && ins.space.as_ref().is_some_and(|x| spaces.contains(x))
                    && ins.constant.is_none()
                    && ins.binding.is_none() => {}
            "affine_components_v1"
                if addresses == ["position", "pivot", "angle", "shear", "scale"]
                    && ins.source.as_ref().is_some_and(|x| spaces.contains(x))
                    && ins.destination.as_ref().is_some_and(|x| spaces.contains(x)) => {}
            "affine_coefficients_v1"
                if addresses == ["a", "b", "c", "d", "tx", "ty"]
                    && ins.source.as_ref().is_some_and(|x| spaces.contains(x))
                    && ins.destination.as_ref().is_some_and(|x| spaces.contains(x)) => {}
            "affine_compose_v1" if addresses == ["parent", "child"] => {}
            "affine_mix_v1" if addresses == ["first", "second", "progress"] => {}
            "affine_apply_v1"
                if addresses == ["transform", "value"]
                    && ins.constant.is_none()
                    && ins.binding.is_none() => {}
            "affine_inverse_v1"
                if addresses == ["transform"]
                    && ins
                        .minimum_rcond
                        .as_deref()
                        .is_some_and(|s| bits(s).is_ok_and(|v| (0.0..1.0).contains(&v))) => {}
            _ => return Err(format!("unsupported or malformed operation {}", ins.op).into()),
        }
        if !matches!(
            ins.ty.kind.as_str(),
            "scalar" | "vec2" | "angle" | "color" | "point" | "vector" | "map"
        ) {
            return Err("unsupported result type".into());
        }
        match ins.ty.kind.as_str() {
            "scalar" | "vec2" | "angle"
                if ins.ty.source.is_none()
                    && ins.ty.destination.is_none()
                    && ins.ty.color_space.is_none() => {}
            "color"
                if ins.ty.source.is_none()
                    && ins.ty.destination.is_none()
                    && matches!(
                        ins.ty.color_space.as_deref(),
                        Some("linear_srgb" | "encoded_srgb")
                    ) => {}
            "point" | "vector"
                if ins.ty.source.as_ref().is_some_and(|x| spaces.contains(x))
                    && ins.ty.destination.is_none()
                    && ins.ty.color_space.is_none() => {}
            "map"
                if ins.ty.source.as_ref().is_some_and(|x| spaces.contains(x))
                    && ins
                        .ty
                        .destination
                        .as_ref()
                        .is_some_and(|x| spaces.contains(x))
                    && ins.ty.color_space.is_none() => {}
            _ => return Err("invalid result space/type".into()),
        }
        let operand = |n: usize| &plan.instructions[ins.operands[n].slot];
        match ins.op.as_str() {
            "constant_v1" => {
                let v = ins.constant.as_ref().unwrap().decode(&spaces)?;
                let (kind, source, destination) = v.kind();
                if kind != ins.ty.kind
                    || source != ins.ty.source.as_deref()
                    || destination != ins.ty.destination.as_deref()
                    || v.color_space() != ins.ty.color_space.as_deref()
                {
                    return Err("constant result type mismatch".into());
                }
            }
            "binding_read_v1" => {
                let binding = binding_lookup
                    .get(ins.binding.as_deref().ok_or("missing binding")?)
                    .ok_or("unknown binding")?;
                let curve = curves.get(&binding.curve).ok_or("unknown binding curve")?;
                let value = curve.default.decode(&spaces)?;
                if ins.ty.kind != value.kind().0
                    || ins.ty.color_space.as_deref() != value.color_space()
                {
                    return Err("binding result type mismatch".into());
                }
            }
            "pack_vec2_v1" => {
                if operand(0).ty.kind != "scalar"
                    || operand(1).ty.kind != "scalar"
                    || ins.ty.kind != "vec2"
                {
                    return Err("pack result/operand type mismatch".into());
                }
            }
            "scalar_math_v1" => {
                if operand(0).ty.kind != "scalar"
                    || operand(1).ty.kind != "scalar"
                    || ins.ty.kind != "scalar"
                {
                    return Err("scalar math result/operand type mismatch".into());
                }
            }
            "color_multiply_v1" => {
                let left = &operand(0).ty;
                let right = &operand(1).ty;
                if left.kind != "color"
                    || right.kind != "color"
                    || left.color_space != right.color_space
                    || ins.ty.kind != "color"
                    || ins.ty.color_space != left.color_space
                {
                    return Err("color multiply result/operand type mismatch".into());
                }
            }
            "radians_v1" => {
                if operand(0).ty.kind != "scalar" || ins.ty.kind != "angle" {
                    return Err("radians result/operand type mismatch".into());
                }
            }
            "spatial_v1" => {
                if operand(0).ty.kind != "vec2"
                    || Some(ins.ty.kind.as_str()) != ins.kind.as_deref()
                    || ins.ty.source.as_ref() != ins.space.as_ref()
                {
                    return Err("spatial result/operand type mismatch".into());
                }
            }
            "affine_components_v1" | "affine_coefficients_v1" => {
                let expected = if ins.op == "affine_components_v1" {
                    vec!["vec2", "vec2", "angle", "vec2", "vec2"]
                } else {
                    vec!["scalar"; 6]
                };
                if ins
                    .operands
                    .iter()
                    .enumerate()
                    .any(|(i, _)| operand(i).ty.kind != expected[i])
                    || ins.ty.kind != "map"
                    || ins.ty.source != ins.source
                    || ins.ty.destination != ins.destination
                {
                    return Err("affine constructor result/operand type mismatch".into());
                }
            }
            "affine_compose_v1" => {
                let parent = &operand(0).ty;
                let child = &operand(1).ty;
                if parent.kind != "map"
                    || child.kind != "map"
                    || child.destination != parent.source
                    || ins.ty.kind != "map"
                    || ins.ty.source != child.source
                    || ins.ty.destination != parent.destination
                {
                    return Err("compose result/operand space mismatch".into());
                }
            }
            "affine_mix_v1" => {
                let a = &operand(0).ty;
                let b = &operand(1).ty;
                if a.kind != "map"
                    || b.kind != "map"
                    || a.source != b.source
                    || a.destination != b.destination
                    || operand(2).ty.kind != "scalar"
                    || ins.ty.kind != "map"
                    || ins.ty.source != a.source
                    || ins.ty.destination != a.destination
                {
                    return Err("mix result/operand space mismatch".into());
                }
            }
            "affine_apply_v1" => {
                let m = &operand(0).ty;
                let p = &operand(1).ty;
                if m.kind != "map"
                    || !matches!(p.kind.as_str(), "point" | "vector")
                    || m.source != p.source
                    || ins.ty.kind != p.kind
                    || ins.ty.source != m.destination
                {
                    return Err("apply result/operand type mismatch".into());
                }
            }
            "affine_inverse_v1" => {
                let m = &operand(0).ty;
                if m.kind != "map"
                    || ins.ty.kind != "map"
                    || ins.ty.source != m.destination
                    || ins.ty.destination != m.source
                {
                    return Err("inverse result/operand space mismatch".into());
                }
            }
            _ => {}
        }
    }
    canonical_order_with_token(plan, token)?;
    for out in &plan.outputs {
        token.checkpoint(PreparationPhase::DerivedValidation)?;
        if out.slot >= plan.instructions.len() || plan.instructions[out.slot].id != out.id {
            return Err("invalid output slot".into());
        }
    }
    token.checkpoint(PreparationPhase::AuthorValidation)?;
    validate_author(plan, &author, token)
}

fn canonical_order_with_token(
    plan: &Plan,
    token: &CancellationToken,
) -> Result<(), EvaluationError> {
    let count = plan.instructions.len();
    let mut by_ordinal = vec![usize::MAX; count];
    for ins in &plan.instructions {
        token.checkpoint(PreparationPhase::DerivedValidation)?;
        if ins.ordinal >= count || by_ordinal[ins.ordinal] != usize::MAX {
            return Err("invalid author signal ordinal".into());
        }
        by_ordinal[ins.ordinal] = ins.slot;
    }
    let mut state = vec![0u8; count];
    let mut next_slot = 0usize;
    for root in by_ordinal {
        token.checkpoint(PreparationPhase::DerivedValidation)?;
        if state[root] == 2 {
            continue;
        }
        state[root] = 1;
        let mut stack = vec![(root, 0usize)];
        while let Some(&(slot, operand_index)) = stack.last() {
            token.checkpoint(PreparationPhase::DerivedValidation)?;
            if operand_index == plan.instructions[slot].operands.len() {
                stack.pop();
                state[slot] = 2;
                if slot != next_slot {
                    return Err("prepared instruction order differs from authored DFS order".into());
                }
                next_slot += 1;
                continue;
            }
            stack.last_mut().unwrap().1 += 1;
            let dependency = plan.instructions[slot].operands[operand_index].slot;
            match state[dependency] {
                0 => {
                    state[dependency] = 1;
                    stack.push((dependency, 0));
                }
                1 => return Err("cyclic prepared dependency".into()),
                _ => {}
            }
        }
    }
    if next_slot != count {
        return Err("incomplete prepared instruction order".into());
    }
    Ok(())
}

fn author_array<'a>(author: &'a Json, field: &str) -> Result<&'a Vec<Json>, String> {
    author
        .get(field)
        .and_then(Json::as_array)
        .ok_or_else(|| format!("missing author {field}"))
}
pub(crate) fn astring<'a>(item: &'a Json, field: &str) -> Result<&'a str, String> {
    item.get(field)
        .and_then(Json::as_str)
        .ok_or_else(|| format!("missing author {field}"))
}
fn arat(item: &Json) -> Result<R, String> {
    let r: Rat = serde_json::from_value(item.clone()).map_err(|_| "invalid author rational")?;
    r.parse()
}
fn author_value(item: &Json, spaces: &HashSet<String>) -> Result<Val, String> {
    let kind = astring(item, "type")?;
    let f = |k: &str| -> Result<f64, String> {
        let x = item
            .get(k)
            .and_then(Json::as_f64)
            .ok_or("invalid author geometry")?;
        if x.is_finite() {
            Ok(x)
        } else {
            Err("nonfinite author geometry".into())
        }
    };
    Ok(match kind {
        "scalar" => {
            keys(item, &["type", "value"], &[])?;
            Val::Scalar(f("value")?)
        }
        "vec2" => {
            keys(item, &["type", "x", "y"], &[])?;
            Val::Vec2(f("x")?, f("y")?)
        }
        "angle" => {
            keys(item, &["type", "radians"], &[])?;
            Val::Angle(f("radians")?)
        }
        "color" => {
            keys(item, &["type", "r", "g", "b", "a", "space"], &[])?;
            let space = astring(item, "space")?;
            let space = ColorSpace::parse(space)?;
            let channels = [f("r")?, f("g")?, f("b")?, f("a")?];
            if channels.iter().any(|x| !(0.0..=1.0).contains(x)) {
                return Err("author color channel outside [0,1]".into());
            }
            Val::Color(channels, space)
        }
        "point" => {
            keys(item, &["type", "space", "x", "y"], &[])?;
            let s = astring(item, "space")?;
            if !spaces.contains(s) {
                return Err("undeclared author point space".into());
            }
            Val::Point(s.into(), f("x")?, f("y")?)
        }
        "vector" => {
            keys(item, &["type", "space", "x", "y"], &[])?;
            let s = astring(item, "space")?;
            if !spaces.contains(s) {
                return Err("undeclared author vector space".into());
            }
            Val::Vector(s.into(), f("x")?, f("y")?)
        }
        "map" => {
            keys(item, &["type", "source", "destination", "matrix"], &[])?;
            let s = astring(item, "source")?;
            let d = astring(item, "destination")?;
            if !spaces.contains(s) || !spaces.contains(d) {
                return Err("undeclared author map space".into());
            }
            let m = item.get("matrix").ok_or("missing author matrix")?;
            keys(m, &["a", "b", "c", "d", "tx", "ty"], &[])?;
            let c = |k: &str| -> Result<f64, String> {
                let x = m
                    .get(k)
                    .and_then(Json::as_f64)
                    .ok_or("invalid author matrix")?;
                if x.is_finite() {
                    Ok(x)
                } else {
                    Err("nonfinite author matrix".into())
                }
            };
            Val::Map(
                s.into(),
                d.into(),
                [c("a")?, c("b")?, c("c")?, c("d")?, c("tx")?, c("ty")?],
            )
        }
        _ => return Err("unsupported author value".into()),
    })
}
fn same_value(a: &Val, b: &Val) -> bool {
    a.wire().ok() == b.wire().ok()
}
fn context(frames: &[Json]) -> Result<(), String> {
    if frames.len() > 64 {
        return Err("resource_limit: context depth".into());
    }
    for f in frames {
        let o = f.as_object().ok_or("invalid source frame")?;
        if o.len() != 2
            || !o.contains_key("label")
            || !o.contains_key("source")
            || astring(f, "label")?.len() > 4096
        {
            return Err("invalid source frame".into());
        }
        if let Some(s) = f.get("source") {
            span(s, false)?;
        } else {
            return Err("source frame requires span".into());
        }
    }
    Ok(())
}
fn context_json(v: &Json) -> Result<(), String> {
    context(v.as_array().ok_or("invalid source context")?)
}
fn span(s: &Json, nullable: bool) -> Result<(), String> {
    if nullable && s.is_null() {
        return Ok(());
    }
    let so = s.as_object().ok_or("invalid source span")?;
    if so.len() != 3
        || !so.contains_key("path")
        || !so.contains_key("line")
        || !so.contains_key("column")
        || astring(s, "path")?.len() > 4096
    {
        return Err("invalid source span".into());
    }
    let positive = |v: &Json| -> Result<(), String> {
        let t = v.as_str().ok_or("invalid source position")?;
        let n = t.parse::<BigInt>().map_err(|_| "invalid source position")?;
        if n <= BigInt::zero() || n.bits() > 4096 || n.to_string() != t {
            return Err("noncanonical source position".into());
        }
        Ok(())
    };
    positive(&s["line"])?;
    if !s["column"].is_null() {
        positive(&s["column"])?;
    }
    path(astring(s, "path")?)
}
pub(crate) struct ResolvedView {
    pub(crate) duration: R,
    pub(crate) pos: R,
    pub(crate) rate: R,
    pub(crate) extent: R,
    pub(crate) start_side: String,
    pub(crate) end_side: String,
}
pub(crate) struct ClockPreparation {
    pub(crate) tempos: Vec<crate::clocks::TempoAxis>,
    pub(crate) views: Vec<ResolvedView>,
    pub(crate) placement_views: Vec<usize>,
}
fn clock_add(a: R, b: R, strict: bool) -> Result<R, String> {
    if strict {
        crate::clocks::add(a, b)
    } else {
        checked(a + b)
    }
}
fn clock_sub(a: R, b: R, strict: bool) -> Result<R, String> {
    if strict {
        crate::clocks::sub(a, b)
    } else {
        checked(a - b)
    }
}
fn clock_mul(a: R, b: R, strict: bool) -> Result<R, String> {
    if strict {
        crate::clocks::mul(a, b)
    } else {
        checked(a * b)
    }
}
fn clock_div(a: R, b: R, strict: bool) -> Result<R, String> {
    if strict {
        crate::clocks::div(a, b)
    } else {
        checked(a / b)
    }
}
fn view_state(
    view: &Json,
    domains: &HashMap<String, String>,
    strict: bool,
    token: &CancellationToken,
) -> Result<ResolvedView, EvaluationError> {
    token.checkpoint(PreparationPhase::ClockAndIndex)?;
    let source = astring(view, "source_domain")?;
    let destination = astring(view, "destination_domain")?;
    if source == destination
        || !domains.contains_key(source)
        || domains.get(source) != domains.get(destination)
    {
        return Err("invalid author view domains".into());
    }
    let base = view.get("base").ok_or("missing author base clock")?;
    keys(
        base,
        &[
            "duration",
            "source_start",
            "source_rate",
            "source_extent",
            "start_side",
            "end_side",
        ],
        &[],
    )?;
    keys(&base["duration"], &["unit", "value"], &[])?;
    let unit = domains.get(source).ok_or("unknown source domain")?;
    if base["duration"]["unit"] != json!(unit) {
        return Err("unsupported author clock unit".into());
    }
    let mut duration = arat(&base["duration"]["value"])?;
    let mut pos = arat(&base["source_start"])?;
    let mut rate = arat(&base["source_rate"])?;
    let extent = arat(&base["source_extent"])?;
    let mut start_side = astring(base, "start_side")?.to_string();
    let mut end_side = astring(base, "end_side")?.to_string();
    side(&start_side)?;
    side(&end_side)?;
    let valid = |duration: &R, pos: &R, rate: &R, extent: &R| -> Result<(), String> {
        if duration <= &R::zero() || rate.is_zero() || extent <= &R::zero() {
            return Err("invalid author clock".into());
        }
        let end = clock_add(
            pos.clone(),
            clock_mul(duration.clone(), rate.clone(), strict)?,
            strict,
        )?;
        if pos < &R::zero() || pos > extent || end < R::zero() || &end > extent {
            return Err("author clock outside source extent".into());
        }
        Ok(())
    };
    valid(&duration, &pos, &rate, &extent)?;
    for (ordinal, op) in view
        .get("operations")
        .and_then(Json::as_array)
        .ok_or("missing view operations")?
        .iter()
        .enumerate()
    {
        token.checkpoint(PreparationPhase::ClockAndIndex)?;
        let outcome: Result<(), String> = (|| {
            match astring(op, "op")? {
                "reverse_v1" => {
                    pos = clock_add(
                        pos.clone(),
                        clock_mul(duration.clone(), rate.clone(), strict)?,
                        strict,
                    )?;
                    rate = -rate.clone();
                    std::mem::swap(&mut start_side, &mut end_side);
                }
                "retime_v1" => {
                    let speed = arat(op.get("speed").ok_or("missing retime speed")?)?;
                    if speed <= R::zero() {
                        return Err("invalid retime speed".into());
                    }
                    duration = clock_div(duration.clone(), speed.clone(), strict)?;
                    rate = clock_mul(rate.clone(), speed, strict)?;
                }
                "trim_v1" => {
                    let start = op.get("start").ok_or("missing trim start")?;
                    let end = op.get("end").ok_or("missing trim end")?;
                    keys(start, &["unit", "value"], &[])?;
                    keys(end, &["unit", "value"], &[])?;
                    if astring(start, "unit")? != unit || astring(end, "unit")? != unit {
                        return Err("unsupported trim unit".into());
                    }
                    let first = arat(&start["value"])?;
                    let last = arat(&end["value"])?;
                    if first < R::zero() || last > duration || first >= last {
                        return Err("invalid trim".into());
                    }
                    let old_start = start_side.clone();
                    let old_end = end_side.clone();
                    start_side = if first.is_zero() {
                        old_start
                    } else if rate.is_negative() {
                        "left".into()
                    } else {
                        "right".into()
                    };
                    end_side = if last == duration {
                        old_end
                    } else if rate.is_negative() {
                        "left".into()
                    } else {
                        "right".into()
                    };
                    pos = clock_add(
                        pos.clone(),
                        clock_mul(first.clone(), rate.clone(), strict)?,
                        strict,
                    )?;
                    duration = clock_sub(last, first, strict)?;
                }
                _ => return Err("unsupported clock operation".into()),
            }
            valid(&duration, &pos, &rate, &extent)?;
            Ok(())
        })();
        if let Err(error) = outcome {
            if strict {
                return Err(format!(
                    "clock view {} operation {} source {} context {}: {error}",
                    astring(view, "id")?,
                    ordinal,
                    op.get("source").unwrap_or(&Json::Null),
                    view["context"]
                )
                .into());
            }
            return Err(error.into());
        }
    }
    Ok(ResolvedView {
        duration,
        pos,
        rate,
        extent,
        start_side,
        end_side,
    })
}
fn validate_author(
    plan: &Plan,
    author: &Json,
    token: &CancellationToken,
) -> Result<ClockPreparation, EvaluationError> {
    token.checkpoint(PreparationPhase::AuthorValidation)?;
    let tables = [
        "domains",
        "curves",
        "views",
        "tempos",
        "placements",
        "bindings",
        "spaces",
        "signals",
        "outputs",
    ];
    let obj = author.as_object().ok_or("author root must be object")?;
    if obj.len() != tables.len() + 4
        || obj.keys().any(|k| {
            !tables.contains(&k.as_str())
                && !["id", "schema", "schema_version", "semantic_profile"].contains(&k.as_str())
        })
    {
        return Err("unknown author root field".into());
    }
    identifier(astring(author, "id")?)?;
    for table in tables {
        token.checkpoint(PreparationPhase::AuthorValidation)?;
        let rows = author_array(author, table)?;
        let ids: Vec<_> = rows
            .iter()
            .map(|r| astring(r, "id").map(str::to_owned))
            .collect::<Result<_, _>>()?;
        unique(ids.iter(), table)?;
    }
    for (table, limit) in [
        ("domains", 10_000),
        ("curves", 10_000),
        ("views", 10_000),
        ("tempos", 10_000),
        ("placements", 10_000),
        ("bindings", 100_000),
        ("spaces", 10_000),
        ("signals", 100_000),
        ("outputs", 10_000),
    ] {
        if author_array(author, table)?.len() > limit {
            return Err(format!("resource_limit: author {table}").into());
        }
    }
    let mut frame_count = 0usize;
    for table in [
        "curves",
        "views",
        "tempos",
        "placements",
        "bindings",
        "signals",
    ] {
        for row in author_array(author, table)? {
            token.checkpoint(PreparationPhase::AuthorValidation)?;
            let frames = row
                .get("context")
                .and_then(Json::as_array)
                .ok_or("missing source context")?;
            frame_count = frame_count
                .checked_add(frames.len())
                .ok_or("resource_limit: source frames")?;
            context(frames)?;
        }
    }
    if frame_count > plan.policy.max_source_frames {
        return Err("resource_limit: source frames".into());
    }
    for row in author_array(author, "domains")? {
        token.checkpoint(PreparationPhase::AuthorValidation)?;
        keys(row, &["id", "unit"], &[])?;
        if !matches!(astring(row, "unit")?, "milliseconds" | "quarters") {
            return Err("unsupported author domain unit".into());
        }
    }
    for row in author_array(author, "spaces")? {
        token.checkpoint(PreparationPhase::AuthorValidation)?;
        keys(row, &["id"], &[])?;
    }
    for row in author_array(author, "curves")? {
        token.checkpoint(PreparationPhase::AuthorValidation)?;
        keys(
            row,
            &["id", "domain", "default", "segments", "context"],
            &[],
        )?;
    }
    for row in author_array(author, "views")? {
        token.checkpoint(PreparationPhase::AuthorValidation)?;
        keys(
            row,
            &[
                "id",
                "source_domain",
                "destination_domain",
                "base",
                "operations",
                "context",
            ],
            &[],
        )?;
        context_json(&row["context"])?;
    }
    for row in author_array(author, "tempos")? {
        token.checkpoint(PreparationPhase::AuthorValidation)?;
        keys(
            row,
            &[
                "id",
                "tempos",
                "meters",
                "extrapolate_before",
                "extrapolate_after",
                "context",
            ],
            &[],
        )?;
        context_json(&row["context"])?;
    }
    for row in author_array(author, "placements")? {
        token.checkpoint(PreparationPhase::AuthorValidation)?;
        keys(row, &["id", "view_id", "at", "tempo_id", "context"], &[])?;
        context_json(&row["context"])?;
    }
    for row in author_array(author, "bindings")? {
        token.checkpoint(PreparationPhase::AuthorValidation)?;
        match astring(row, "kind")? {
            "placed_v1" => keys(
                row,
                &["kind", "id", "curve_id", "placement_id", "context"],
                &[],
            )?,
            "local_v1" => keys(row, &["kind", "id", "curve_id", "view_id", "context"], &[])?,
            _ => return Err("unsupported author binding kind".into()),
        }
        context_json(&row["context"])?;
    }
    for row in author_array(author, "signals")? {
        token.checkpoint(PreparationPhase::AuthorValidation)?;
        let fields: &[&str] = match astring(row, "op")? {
            "constant_v1" => &["value"],
            "binding_read_v1" => &["binding_id"],
            "pack_vec2_v1" => &["x", "y"],
            "scalar_math_v1" => &["operator", "left", "right"],
            "color_multiply_v1" => &["left", "right"],
            "radians_v1" => &["value"],
            "spatial_v1" => &["value", "space", "kind"],
            "affine_components_v1" => &[
                "source",
                "destination",
                "position",
                "pivot",
                "angle",
                "shear",
                "scale",
            ],
            "affine_coefficients_v1" => &["source", "destination", "a", "b", "c", "d", "tx", "ty"],
            "affine_compose_v1" => &["parent", "child"],
            "affine_mix_v1" => &["first", "second", "progress"],
            "affine_apply_v1" => &["transform", "value"],
            "affine_inverse_v1" => &["transform", "minimum_rcond"],
            _ => return Err("unsupported author operation".into()),
        };
        let mut required = vec!["id", "op", "context", "declared_type", "declared_query"];
        required.extend(fields);
        keys(row, &required, &[])?;
        context_json(&row["context"])?;
    }
    for (rows, derived) in [
        (
            author_array(author, "domains")?,
            plan.domains
                .iter()
                .map(|x| x.id.as_str())
                .collect::<Vec<_>>(),
        ),
        (
            author_array(author, "spaces")?,
            plan.spaces.iter().map(String::as_str).collect(),
        ),
    ] {
        if rows.len() != derived.len() {
            return Err("author table length mismatch".into());
        }
        for (row, id) in rows.iter().zip(derived) {
            token.checkpoint(PreparationPhase::AuthorValidation)?;
            if astring(row, "id")? != id {
                return Err("author table ID mismatch".into());
            }
        }
    }
    for (row, domain) in author_array(author, "domains")?.iter().zip(&plan.domains) {
        token.checkpoint(PreparationPhase::AuthorValidation)?;
        if astring(row, "unit")? != domain.unit {
            return Err(if plan.clock_profile.is_some() {
                "author domain unit mismatch"
            } else {
                "unsupported author domain unit"
            }
            .into());
        }
    }
    let spaces: HashSet<_> = plan.spaces.iter().cloned().collect();
    let ac = author_array(author, "curves")?;
    if ac.len() != plan.curves.len() {
        return Err("author curve count mismatch".into());
    }
    for (row, c) in ac.iter().zip(&plan.curves) {
        token.checkpoint(PreparationPhase::AuthorValidation)?;
        if astring(row, "id")? != c.id
            || astring(row, "domain")? != c.domain
            || row.get("context") != Some(&json!(c.context))
            || !same_value(
                &author_value(
                    row.get("default").ok_or("missing author curve default")?,
                    &spaces,
                )?,
                &c.default.decode(&spaces)?,
            )
        {
            return Err("author curve metadata/value mismatch".into());
        }
        let segs = row
            .get("segments")
            .and_then(Json::as_array)
            .ok_or("missing author segments")?;
        if segs.len() > 100_000 {
            return Err("resource_limit: author segments".into());
        }
        if segs.len() != c.steps.len() + c.tweens.len() {
            return Err("author segment count mismatch".into());
        }
        let mut sorted = segs
            .iter()
            .enumerate()
            .map(|(ordinal, x)| {
                token.checkpoint(PreparationPhase::AuthorValidation)?;
                Ok((arat(&x["start"])?, ordinal, x))
            })
            .collect::<Result<Vec<_>, EvaluationError>>()?;
        sorted.sort_by(|a, b| a.0.cmp(&b.0));
        let mut step_index = 0;
        let mut tween_index = 0;
        for (_, ordinal, seg) in &sorted {
            token.checkpoint(PreparationPhase::AuthorValidation)?;
            if astring(seg, "op")? == "tween_v1" {
                keys(
                    seg,
                    &["op", "source", "start", "end", "from", "to", "ease"],
                    &[],
                )?;
                span(&seg["source"], true)?;
                let tween = c
                    .tweens
                    .get(tween_index)
                    .ok_or("author tween count mismatch")?;
                tween_index += 1;
                if tween.ordinal != *ordinal
                    || seg.get("source") != Some(&tween.source.clone().unwrap_or(Json::Null))
                    || arat(&seg["start"])? != tween.start.parse()?
                    || arat(&seg["end"])? != tween.end.parse()?
                    || astring(seg, "ease")? != tween.ease
                    || !same_value(
                        &author_value(&seg["from"], &spaces)?,
                        &tween.from_value.decode(&spaces)?,
                    )
                    || !same_value(
                        &author_value(&seg["to"], &spaces)?,
                        &tween.to.decode(&spaces)?,
                    )
                {
                    return Err("unsupported or mismatched author tween".into());
                }
                continue;
            }
            let step = c
                .steps
                .get(step_index)
                .ok_or("author step count mismatch")?;
            step_index += 1;
            keys(seg, &["op", "source", "start", "value"], &[])?;
            span(&seg["source"], true)?;
            if astring(seg, "op")? != "step_v1"
                || seg.get("source") != Some(&step.source.clone().unwrap_or(Json::Null))
                || seg.get("start")
                    != Some(
                        &json!({"numerator":step.start.numerator,"denominator":step.start.denominator}),
                    )
                || !same_value(
                    &author_value(
                        seg.get("value").ok_or("missing author step value")?,
                        &spaces,
                    )?,
                    &step.value.decode(&spaces)?,
                )
            {
                return Err("unsupported or mismatched author step".into());
            }
        }
        if step_index != c.steps.len() || tween_index != c.tweens.len() {
            return Err("author segment count mismatch".into());
        }
    }
    let at = author_array(author, "tempos")?;
    if at.len() != plan.tempos.len() || (at.is_empty() != plan.tempos.is_empty()) {
        return Err("author tempo count mismatch".into());
    }
    let event_count = plan
        .tempos
        .iter()
        .try_fold(0usize, |count, t| {
            count
                .checked_add(t.tempos.len())?
                .checked_add(t.meters.len())
        })
        .ok_or("resource_limit: tempo events")?;
    if event_count > 100_000 {
        return Err("resource_limit: tempo events".into());
    }
    token.checkpoint(PreparationPhase::ClockAndIndex)?;
    let mut axes = Vec::new();
    let mut phase = PreparationPhase::ClockAndIndex;
    for (row, tempo) in at.iter().zip(&plan.tempos) {
        token.checkpoint(phase)?;
        if row != &json!(tempo) {
            return Err("derived tempo differs from author".into());
        }
        axes.push(crate::clocks::TempoAxis::new_with_token(tempo, token)?);
    }
    let av = author_array(author, "views")?;
    let view_index: HashMap<_, _> = av
        .iter()
        .enumerate()
        .map(|(i, v)| (v["id"].as_str().unwrap_or(""), i))
        .collect();
    let tempo_index: HashMap<_, _> = plan
        .tempos
        .iter()
        .enumerate()
        .map(|(i, t)| (t.id.as_str(), i))
        .collect();
    let domain_ids: HashMap<_, _> = plan
        .domains
        .iter()
        .map(|d| (d.id.clone(), d.unit.clone()))
        .collect();
    let mut destinations = HashSet::new();
    for view in av {
        token.checkpoint(phase)?;
        if !destinations.insert(astring(view, "destination_domain")?) {
            return Err("duplicate view destination".into());
        }
    }
    for view in av {
        token.checkpoint(phase)?;
        if destinations.contains(astring(view, "source_domain")?) {
            return Err("view source is another view destination".into());
        }
    }
    let op_count = av
        .iter()
        .try_fold(0usize, |count, view| {
            count.checked_add(view.get("operations")?.as_array()?.len())
        })
        .ok_or("invalid or oversized author clock operations")?;
    if op_count > 100_000 {
        return Err("resource_limit: author clock operations".into());
    }
    let mut states = Vec::new();
    for view in av {
        token.checkpoint(phase)?;
        states.push(view_state(
            view,
            &domain_ids,
            plan.clock_profile.is_some(),
            token,
        )?);
        let ops = view
            .get("operations")
            .and_then(Json::as_array)
            .ok_or("missing author clock operations")?;
        for op in ops {
            token.checkpoint(phase)?;
            let fields: &[&str] = match astring(op, "op")? {
                "reverse_v1" => &["op", "source"],
                "retime_v1" => &["op", "speed", "source"],
                "trim_v1" => &["op", "start", "end", "source"],
                _ => return Err("unsupported author clock operation".into()),
            };
            keys(op, fields, &[])?;
            span(&op["source"], true)?;
        }
    }
    let has_local = author_array(author, "bindings")?
        .iter()
        .any(|b| b["kind"] == "local_v1");
    if has_local != !plan.local_clocks.is_empty()
        || (has_local && av.len() != plan.local_clocks.len())
    {
        return Err("author local clock count mismatch".into());
    }
    if has_local {
        for ((view, clock), state) in av.iter().zip(&plan.local_clocks).zip(&states) {
            token.checkpoint(phase)?;
            if astring(view, "id")? != clock.id
                || astring(view, "source_domain")? != clock.source_domain
                || astring(view, "destination_domain")? != clock.destination_domain
                || domain_ids.get(&clock.source_domain) != Some(&clock.unit)
                || view.get("context") != Some(&json!(clock.context))
                || [
                    (&clock.duration, &state.duration),
                    (&clock.source_start, &state.pos),
                    (&clock.source_rate, &state.rate),
                    (&clock.source_extent, &state.extent),
                ]
                .iter()
                .any(|(d, e)| d.parse().ok().as_ref() != Some(*e))
                || clock.start_side != state.start_side
                || clock.end_side != state.end_side
            {
                return Err("resolved local clock differs from author history".into());
            }
        }
    }
    let ap = author_array(author, "placements")?;
    if ap.len() != plan.clocks.len() {
        return Err("author placement count mismatch".into());
    }
    let offset_count = ap
        .iter()
        .try_fold(0usize, |count, placement| {
            count.checked_add(placement.get("at")?.get("offsets")?.as_array()?.len())
        })
        .ok_or("invalid or oversized placement offsets")?;
    if offset_count > 100_000 {
        return Err("resource_limit: placement offsets".into());
    }
    let mut placement_views = Vec::with_capacity(ap.len());
    for (row, clock) in ap.iter().zip(&plan.clocks) {
        token.checkpoint(phase)?;
        if astring(row, "id")? != clock.id || row.get("context") != Some(&json!(clock.context)) {
            return Err("author placement metadata mismatch".into());
        }
        let view_number = *view_index
            .get(astring(row, "view_id")?)
            .ok_or("unknown author placement view")?;
        placement_views.push(view_number);
        let view = &av[view_number];
        if astring(view, "source_domain")? != clock.source_domain
            || astring(view, "destination_domain")? != clock.destination_domain
        {
            return Err("author clock domain mismatch".into());
        }
        let state = &states[view_number];
        let unit = domain_ids
            .get(&clock.source_domain)
            .ok_or("unknown clock domain")?;
        let tempo_id = row.get("tempo_id").and_then(Json::as_str);
        if (unit == "quarters") != (clock.unit.as_deref() == Some("quarters"))
            || (unit == "quarters" && clock.tempo.as_deref() != tempo_id)
            || (unit == "milliseconds" && (clock.unit.is_some() || clock.tempo.is_some()))
        {
            return Err("author clock unit/tempo mismatch".into());
        }
        let axis = tempo_id
            .map(|id| {
                tempo_index
                    .get(id)
                    .map(|i| &axes[*i])
                    .ok_or("unknown placement tempo")
            })
            .transpose()?;
        let at = row.get("at").ok_or("missing author placement instant")?;
        keys(at, &["anchor_ms", "offsets"], &[])?;
        let mut start = arat(at.get("anchor_ms").ok_or("missing placement anchor")?)?;
        let offsets = at
            .get("offsets")
            .and_then(Json::as_array)
            .ok_or("missing placement offsets")?;
        if offsets.len() > 100_000 {
            return Err("resource_limit: placement offsets".into());
        }
        for (ordinal, offset) in offsets.iter().enumerate() {
            token.checkpoint(phase)?;
            let outcome: Result<R, String> = (|| {
                keys(offset, &["unit", "value"], &[])?;
                let value = arat(&offset["value"])?;
                Ok(match astring(offset, "unit")? {
                    "milliseconds" => {
                        if plan.clock_profile.is_some() {
                            crate::clocks::add(start.clone(), value)?
                        } else {
                            checked(start.clone() + value)?
                        }
                    }
                    musical @ ("quarters" | "pulses") => axis
                        .as_ref()
                        .ok_or("musical offset requires tempo")?
                        .offset(&start, &value, musical)?,
                    _ => return Err("unsupported placement offset unit".into()),
                })
            })();
            start = outcome.map_err(|e| {
                if plan.clock_profile.is_some() {
                    format!(
                        "placement {} offset {} unit {} context {}: {e}",
                        clock.id,
                        ordinal,
                        offset.get("unit").unwrap_or(&Json::Null),
                        row["context"]
                    )
                } else {
                    e
                }
            })?;
        }
        let end_result = if unit == "quarters" {
            axis.as_ref().ok_or("quarter clock requires tempo")?.offset(
                &start,
                &state.duration,
                "quarters",
            )
        } else if plan.clock_profile.is_some() {
            crate::clocks::add(start.clone(), state.duration.clone())
        } else {
            checked(start.clone() + state.duration.clone())
        };
        let end = end_result.map_err(|e| {
            if plan.clock_profile.is_some() {
                format!(
                    "placement {} duration {} context {}: {e}",
                    clock.id, unit, row["context"]
                )
            } else {
                e
            }
        })?;
        if [
            (&clock.start_ms, &start),
            (&clock.end_ms, &end),
            (&clock.duration, &state.duration),
            (&clock.source_start, &state.pos),
            (&clock.source_rate, &state.rate),
            (&clock.source_extent, &state.extent),
        ]
        .iter()
        .any(|(derived, expected)| derived.parse().ok().as_ref() != Some(*expected))
            || clock.start_side != state.start_side
            || clock.end_side != state.end_side
        {
            return Err("resolved clock differs from author history".into());
        }
    }
    phase = PreparationPhase::AuthorValidation;
    token.checkpoint(phase)?;
    let ab = author_array(author, "bindings")?;
    if ab.len() != plan.bindings.len() {
        return Err("author binding count mismatch".into());
    }
    for (row, b) in ab.iter().zip(&plan.bindings) {
        token.checkpoint(phase)?;
        if astring(row, "id")? != b.id
            || astring(row, "curve_id")? != b.curve
            || row.get("context") != Some(&json!(b.context))
        {
            return Err("unsupported or mismatched author binding".into());
        }
        match astring(row, "kind")? {
            "placed_v1"
                if b.kind.is_none()
                    && row.get("placement_id") == b.clock.as_ref().map(|x| json!(x)).as_ref() => {}
            "local_v1"
                if b.kind.as_deref() == Some("local_v1")
                    && row.get("view_id") == b.view.as_ref().map(|x| json!(x)).as_ref() => {}
            _ => return Err("unsupported or mismatched author binding".into()),
        }
    }
    let sig = author_array(author, "signals")?;
    let binding_index: HashMap<_, _> = plan
        .bindings
        .iter()
        .enumerate()
        .map(|(i, b)| (b.id.as_str(), i))
        .collect();
    let local_view_index: HashMap<_, _> = plan
        .local_clocks
        .iter()
        .enumerate()
        .map(|(i, v)| (v.id.as_str(), i))
        .collect();
    if sig.len() != plan.instructions.len() {
        return Err("author instruction count mismatch".into());
    }
    for ins in &plan.instructions {
        token.checkpoint(phase)?;
        let row = sig.get(ins.ordinal).ok_or("author ordinal out of range")?;
        if astring(row, "id")? != ins.id
            || astring(row, "op")? != ins.op
            || row.get("context") != Some(&json!(ins.context))
        {
            return Err("author instruction metadata mismatch".into());
        }
        if !row["declared_type"].is_null() {
            let d = &row["declared_type"];
            let mut expected = json!({"kind":ins.ty.kind});
            if let Some(s) = &ins.ty.source {
                expected["source"] = json!(s);
            }
            if let Some(s) = &ins.ty.destination {
                expected["destination"] = json!(s);
            }
            if let Some(s) = &ins.ty.color_space {
                expected["color_space"] = json!(s);
            }
            if d != &expected {
                return Err("declared author type mismatch".into());
            }
        }
        let declared: Option<Option<String>> = if row["declared_query"].is_null() {
            None
        } else {
            let d = &row["declared_query"];
            Some(match astring(d, "kind")? {
                "global" => {
                    keys(d, &["kind"], &[])?;
                    None
                }
                "local" => {
                    keys(d, &["kind", "domain"], &[])?;
                    let id = astring(d, "domain")?;
                    if !domain_ids.contains_key(id) {
                        return Err("unknown declared query domain".into());
                    }
                    Some(id.to_string())
                }
                _ => return Err("unsupported declared query".into()),
            })
        };
        let mut inferred: Option<Option<String>> = if ins.op == "binding_read_v1" {
            let b = &plan.bindings[*binding_index
                .get(ins.binding.as_deref().ok_or("missing binding")?)
                .ok_or("unknown binding")?];
            if b.kind.as_deref() == Some("local_v1") {
                let view = &plan.local_clocks[*local_view_index
                    .get(b.view.as_deref().ok_or("missing local view")?)
                    .ok_or("unknown local clock")?];
                Some(Some(view.destination_domain.clone()))
            } else {
                Some(None)
            }
        } else {
            None
        };
        for operand in &ins.operands {
            token.checkpoint(phase)?;
            if let Some(q) = &plan.instructions[operand.slot].query {
                let dependency = Some(q.local_domain.clone());
                if inferred.is_some() && inferred != dependency {
                    return Err("contradictory query dependencies".into());
                }
                inferred = dependency;
            }
        }
        if let Some(d) = declared.clone() {
            if inferred.is_some() && inferred != Some(d.clone()) {
                return Err("declared query contradicts inference".into());
            }
            inferred = Some(d);
        }
        if ins.query.as_ref().map(|q| q.local_domain.clone()) != inferred {
            return Err(if plan.clock_profile.is_none() && declared.is_some() {
                "unsupported or mismatched declared query"
            } else {
                "inferred author query mismatch"
            }
            .into());
        }
        match ins.op.as_str() {
            "constant_v1" => {
                if !same_value(
                    &author_value(row.get("value").ok_or("missing author constant")?, &spaces)?,
                    &ins.constant.as_ref().unwrap().decode(&spaces)?,
                ) {
                    return Err("author constant mismatch".into());
                }
            }
            "binding_read_v1" => {
                if row.get("binding_id") != ins.binding.as_ref().map(|x| json!(x)).as_ref() {
                    return Err("author binding reference mismatch".into());
                }
            }
            "spatial_v1"
                if row.get("space") != ins.space.as_ref().map(|x| json!(x)).as_ref()
                    || row.get("kind") != ins.kind.as_ref().map(|x| json!(x)).as_ref() =>
            {
                return Err("author spatial mismatch".into())
            }
            "scalar_math_v1"
                if row.get("operator") != ins.operator.as_ref().map(|x| json!(x)).as_ref() =>
            {
                return Err("author scalar operator mismatch".into())
            }
            "affine_components_v1" | "affine_coefficients_v1"
                if row.get("source") != ins.source.as_ref().map(|x| json!(x)).as_ref()
                    || row.get("destination")
                        != ins.destination.as_ref().map(|x| json!(x)).as_ref() =>
            {
                return Err("author affine spaces mismatch".into())
            }
            "affine_inverse_v1" => {
                let author_rcond = row
                    .get("minimum_rcond")
                    .and_then(Json::as_f64)
                    .ok_or("invalid author minimum_rcond")?;
                let wire_rcond = bits(
                    ins.minimum_rcond
                        .as_deref()
                        .ok_or("missing minimum_rcond")?,
                )?;
                if author_rcond.to_bits() != wire_rcond.to_bits() {
                    return Err("author minimum_rcond mismatch".into());
                }
            }
            _ => {}
        }
        for op in &ins.operands {
            token.checkpoint(phase)?;
            let reference = row.get(&op.address).ok_or("missing author operand")?;
            keys(reference, &["id"], &[])?;
            if reference.get("id") != Some(&json!(plan.instructions[op.slot].id)) {
                return Err("author operand reference mismatch".into());
            }
        }
    }
    let outs = author_array(author, "outputs")?;
    for out in outs {
        token.checkpoint(phase)?;
        keys(out, &["id"], &[])?;
    }
    if outs.len() != plan.outputs.len()
        || outs
            .iter()
            .zip(&plan.outputs)
            .any(|(a, b)| a.get("id") != Some(&json!(b.id)))
    {
        return Err("author output mismatch".into());
    }
    token.checkpoint(PreparationPhase::ClockAndIndex)?;
    Ok(ClockPreparation {
        tempos: axes,
        views: states,
        placement_views,
    })
}
