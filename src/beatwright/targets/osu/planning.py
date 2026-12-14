"""Captured project entry points for inspectable osu! delivery plans."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Sequence
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import cast

from beatwright.model import JsonObject
from beatwright.project import load_project
from beatwright.project.canvas import canvas_size
from beatwright.render.composition_svg import RASTER_BACKEND
from beatwright.runtime.resources import ValidatedSceneSet
from beatwright.runtime.visibility import SourceMember, sweep_visibility
from beatwright.targets.osu.bake import (
    OsuAssetBudget,
    PhysicalOutputEstimate,
    PreparedOsuScene,
    admit_physical_outputs,
    estimate_osu_operation,
    prepare_osu_scene,
)
from beatwright.targets.osu.canvas import canvas_projection
from beatwright.targets.osu.clip import (
    SceneScopeProof,
    plan_canvas_scope,
    prepare_canvas_scope,
    prove_scope_scenes,
    retime_canvas_scope,
)
from beatwright.targets.osu.commands import DrawOsuUnsupported, _opacity_command_count
from beatwright.targets.osu.scene_plan import (
    OsuScenePlan,
    TargetOperation,
    _exact,
    plan_osu_scene,
)
from beatwright.targets.osu.set_plan import (
    OsuSetPlan,
    ScopeState,
    SourceUnit,
    TargetSlot,
    conflict_spans,
    fractional_canvas_edges,
    source_units,
)


def _scope_states(
    preliminary: Sequence[OsuScenePlan],
    units: Sequence[SourceUnit],
    first: int,
    end: int,
    *,
    allow_static_bake: bool,
    scope_id: str,
    scene_proofs: Sequence[SceneScopeProof],
) -> TargetSlot:
    selection = tuple((u.scene_index, i) for u in units[first:end] for i in range(u.first, u.end))
    windows: tuple[tuple[int, int, Fraction, Fraction], ...] = tuple(
        (
            si,
            ri,
            *cast(
                "tuple[Fraction, Fraction]",
                preliminary[si].scene.rects[ri].exact_window
                or (preliminary[si].scene.start_ms, preliminary[si].scene.end_ms),
            ),
        )
        for si, ri in selection
    )
    sweep = sweep_visibility(windows)
    sweep.validate_integer_boundaries()
    groups: dict[tuple[SourceMember, ...], list[tuple[Fraction, Fraction]]] = {}
    for interval in sweep.intervals:
        if interval.active:
            groups.setdefault(interval.active, []).append((interval.start, interval.end))
    from beatwright.targets.osu import bake as bounds

    if len(groups) > bounds.MAX_BAKES:
        raise DrawOsuUnsupported(
            f"scope captures required {len(groups)}, limit {bounds.MAX_BAKES}, phase visibility admission, span {first}:{end}"
        )
    complete = (
        selection
        == tuple((si, ri) for si, p in enumerate(preliminary) for ri in range(len(p.scene.rects)))
        and len(sweep.intervals) == 1
    )
    states = []
    for active, runs in groups.items():
        selection_arg = None if complete else tuple((m.scene_index, m.row_index) for m in active)
        window_arg = None if complete else runs[0]
        scope = plan_canvas_scope(
            preliminary,
            allow_static_bake=allow_static_bake,
            selection=selection_arg,
            window=window_arg,
            scope_id=scope_id,
            scene_proofs=scene_proofs,
        )
        key = hashlib.sha256(
            json.dumps(
                {
                    "sources": [
                        (
                            p.scene.digest,
                            p.scene.plan_sha256,
                            scene_proofs[si].raw_sha256,
                        )
                        for si, p in enumerate(preliminary)
                    ],
                    "selection": scope.selection,
                    "profiles": [
                        p.scene.composition.profile if p.scene.composition else None
                        for p in preliminary
                    ],
                    "projection": dict(preliminary[0].projection),
                    "clip_basis": "native_logical_and_physical_viewport",
                    "backend": RASTER_BACKEND,
                    "registration": "target_reference_stage_pixels_v2",
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        states.append(ScopeState(scope, key, tuple(runs)))
    return TargetSlot(states=tuple(states), sweep=sweep)


def _compile_set(
    resources: ValidatedSceneSet, project: JsonObject, *, directory: Path, allow_static_bake: bool
) -> OsuSetPlan:
    if type(allow_static_bake) is not bool:
        raise TypeError("allow_static_bake requires bool")
    scenes = tuple(resources.draws.values())
    if not 1 <= len(scenes) <= 4:
        raise DrawOsuUnsupported("osu! target planning requires one to four scenes")
    projection = canvas_projection(project)
    preliminary = tuple(
        OsuScenePlan(
            scene,
            tuple(projection.items()),
            (),
            "Scene canvas differs from project canvas"
            if (scene.canvas_width, scene.canvas_height)
            != (projection["source_width"], projection["source_height"])
            else None,
        )
        for scene in scenes
    )
    if any(p.scene_error for p in preliminary):
        return OsuSetPlan(
            preliminary, (), (), 0, next(p.scene_error for p in preliminary if p.scene_error)
        )
    slots: list[TargetSlot] = []
    units: tuple[SourceUnit, ...] = ()
    plans: tuple[OsuScenePlan, ...] | list[OsuScenePlan] = preliminary
    estimates: list[PhysicalOutputEstimate] = []
    tests = 0
    try:
        units = source_units(scenes, projection)
        spans, tests = conflict_spans(units, clip_boundary=fractional_canvas_edges(projection))
        scene_proofs = prove_scope_scenes(preliminary) if spans else ()
        scope_slots: dict[int, TargetSlot] = {}
        covered: set[int] = set()
        for number, (first, end) in enumerate(spans):
            scope_id = (
                "implicit_canvas_clip" if len(spans) == 1 else f"implicit_canvas_clip_{number}"
            )
            scope_slots[first] = _scope_states(
                preliminary,
                units,
                first,
                end,
                allow_static_bake=allow_static_bake,
                scope_id=scope_id,
                scene_proofs=scene_proofs,
            )
            covered.update(range(first, end))
        # Send only rows outside the canvas captures to the direct adapter.
        retained_rows: dict[int, set[int]] = {si: set() for si in range(len(scenes))}
        if units:
            for index, unit in enumerate(units):
                if index not in covered:
                    retained_rows[unit.scene_index].update(range(unit.first, unit.end))
        else:
            retained_rows = {si: set(range(len(scene.rects))) for si, scene in enumerate(scenes)}
        rebuilt: list[OsuScenePlan] = []
        assets: dict[str, bytes] = {}
        image_facts: dict[tuple[str, int, int], bool] = {}
        for si, plan in enumerate(preliminary):
            if not retained_rows[si]:
                rebuilt.append(plan)
                continue
            # Retained affine rows may require native map evaluation during planning.
            full = plan_osu_scene(
                plan.scene,
                project,
                directory=directory,
                image_facts=image_facts,
                motion_proofs={
                    u.first: u.motion for u in units if u.scene_index == si and u.motion is not None
                },
            )
            ops = []
            for op in full.operations:
                if op.first not in retained_rows[si]:
                    continue
                retained: list[tuple[str, bytes]] = []
                for path, data in op.assets:
                    if path in assets and assets[path] != data:
                        raise DrawOsuUnsupported("Conflicting direct assets share a target path")
                    retained.append((path, assets.setdefault(path, data)))
                ops.append(replace(op, assets=tuple(retained)))
            rebuilt.append(replace(full, operations=tuple(ops)))
        plans = tuple(rebuilt)
        if units:
            pending: list[TargetOperation] = []
            pending_scene = 0

            def flush() -> None:
                if pending:
                    slots.append(
                        TargetSlot(
                            scene_plan=replace(plans[pending_scene], operations=tuple(pending))
                        )
                    )
                    pending.clear()

            for index, unit in enumerate(units):
                if index in scope_slots:
                    flush()
                    slots.append(scope_slots[index])
                if index in covered:
                    continue
                if pending_scene != unit.scene_index:
                    flush()
                pending_scene = unit.scene_index
                pending.extend(
                    op for op in plans[unit.scene_index].operations if op.first == unit.first
                )
            flush()
        else:
            slots = [TargetSlot(scene_plan=p) for p in plans]
        estimates = []
        for output_index, slot in enumerate(slots):
            if slot.scene_plan is not None:
                estimates.extend(
                    replace(estimate_osu_operation(slot.scene_plan, op), output_index=output_index)
                    for op in slot.scene_plan.operations
                )
                continue
            for state in slot.states:
                scope = state.scope
                estimates.append(
                    PhysicalOutputEstimate(
                        owners=tuple(dict.fromkeys(m.scene_id for m in scope.members)),
                        output_index=output_index,
                        capture_cost=scope.capture_cost,
                        source_path=(scope.scope_id,),
                        classification="bounded_raster_bake",
                        capture_key=state.capture_key,
                        runs=state.runs,
                        samples=len({si for si, _ in scope.selection}),
                        raster_count=1,
                        raster_work_pixels=scope.work,
                        raster_asset_pixels=projection["reference_width"]
                        * projection["reference_height"],
                        peak_surface_pixels=scope.peak,
                        commands=sum(
                            2 + _opacity_command_count(None, start) for start, _ in state.runs
                        ),
                    )
                )
        costs = admit_physical_outputs(estimates, allow_static_bake=allow_static_bake)
        costs.update(
            {
                "scope_captures": sum(len(slot.states) for slot in slots),
                "scope_visible_runs": sum(
                    len(state.runs) for slot in slots for state in slot.states
                ),
                "scope_scene_samples": sum(e.samples for e in estimates if e.capture_key),
                "capture_scene_samples": sum(e.samples for e in estimates),
                "visibility_events": sum(len(slot.sweep.events) for slot in slots if slot.sweep),
                "visibility_membership_work": sum(slot.sweep.work for slot in slots if slot.sweep),
                "boundary_conflict_tests": tests,
                "source_image_alpha_inspection_pixels": sum(
                    op.source_inspection_pixels for p in plans for op in p.operations
                ),
                "held_motion_pose_proof_work": sum(
                    getattr(op.motion, "proof_work", 0) for p in plans for op in p.operations
                ),
            }
        )
        capture_costs = [e.capture_cost for e in estimates if e.capture_cost is not None]
        for field in (
            "native_active_rows",
            "native_active_passes",
            "native_plan_instructions",
            "rendered_rows",
            "rendered_passes",
            "image_uses",
            "glyph_uses",
            "embedded_assets",
            "embedded_asset_pixels",
            "backend_decode_pixels_upper_bound",
            "pass_work_pixels",
            "svg_allocation_bytes",
            "svg_layer_count",
        ):
            costs[field] = sum(getattr(cost, field) for cost in capture_costs)
        costs["capture_peak_surface_pixels"] = max(
            (cost.peak_surface_pixels for cost in capture_costs), default=0
        )
        costs["svg_peak_live_bytes"] = max(
            (cost.svg_peak_live_bytes for cost in capture_costs), default=0
        )
        costs["svg_max_buffer_bytes"] = max(
            (cost.svg_max_buffer_bytes for cost in capture_costs), default=0
        )
        return OsuSetPlan(
            plans,
            tuple(slots),
            tuple(costs.items()),
            tests,
            units=units,
            estimates=tuple(estimates),
        )
    except (ValueError, OSError) as error:
        classified = tuple(plans) if len(plans) == len(preliminary) else preliminary
        return OsuSetPlan(
            classified,
            tuple(slots) if classified != preliminary else (),
            (),
            tests,
            str(error),
            units=units,
            estimates=tuple(estimates),
        )


def _bind_sample(
    sample: Callable[[str, Fraction], JsonObject], scene_id: str
) -> Callable[[Fraction], JsonObject]:
    """Bind the scene ID for a sampler that takes only a time."""
    return lambda time: sample(scene_id, time)


def _set_report(
    plan: OsuSetPlan, resources: ValidatedSceneSet, *, allow_static_bake: bool
) -> JsonObject:
    outputs: list[JsonObject] = []
    covered: dict[str, list[str]] = {}
    scene_order = {p.scene.id: si for si, p in enumerate(plan.scenes)}
    for index, slot in enumerate(plan.slots):
        if slot.scene_plan is not None:
            p = slot.scene_plan
            outputs.append(
                {
                    "kind": "scene",
                    "output_id": f"scene:{scene_order[p.scene.id]}:slot:{index}",
                    "output_index": index,
                    "source_scene_ids": [p.scene.id],
                    "source_ranges": [[op.first, op.end] for op in p.operations],
                }
            )
            continue
        s = slot.states[0].scope
        sweep = slot.sweep
        if sweep is None:
            raise ValueError("Capture slot requires an exact visibility sweep")
        members = {
            (m.scene_id, m.index): m.to_dict() for state in slot.states for m in state.scope.members
        }
        members = dict(
            sorted(members.items(), key=lambda pair: (scene_order[pair[0][0]], pair[0][1]))
        )
        scene_ids = list(dict.fromkeys(m["scene_id"] for m in members.values()))
        all_passes = {
            (p.scene_id, p.id): p.to_dict() for state in slot.states for p in state.scope.passes
        }
        pass_order = {
            (p.scene.id, row.id): (si, i)
            for si, p in enumerate(plan.scenes)
            if p.scene.composition
            for i, row in enumerate(p.scene.composition.passes)
        }
        passes = [
            value for key, value in sorted(all_passes.items(), key=lambda pair: pass_order[pair[0]])
        ]
        for scene_id in scene_ids:
            covered.setdefault(scene_id, []).append(s.scope_id)
        outputs.append(
            {
                "kind": "canvas_scope",
                "output_id": s.scope_id,
                "output_index": index,
                "source_scene_ids": scene_ids,
                "proof": s.proof,
                "members": list(members.values()),
                "passes": passes,
                "clip_profiles": [
                    p.scene.composition.profile if p.scene.composition else None
                    for p in plan.scenes
                ],
                "capture_policy": "constant_bindings_selected_by_exact_authored_visibility",
                "visibility": {
                    **sweep.report(),
                    "window_policy": "start_inclusive_end_exclusive",
                    "intervals": [
                        {
                            "start_ms": _exact(i.start),
                            "end_ms": _exact(i.end),
                            "side": "right",
                            "members": [[m.scene_index, m.row_index] for m in i.active],
                        }
                        for i in sweep.intervals
                    ],
                },
                "states": [
                    {
                        "state_index": n,
                        "capture_key": state.capture_key,
                        "members": [m.to_dict() for m in state.scope.members],
                        "passes": [p.to_dict() for p in state.scope.passes],
                        "runs": [
                            {"start_ms": _exact(a), "end_ms": _exact(b)} for a, b in state.runs
                        ],
                    }
                    for n, state in enumerate(slot.states)
                ],
            }
        )
    return {
        "format": "beatwright.osu_target_plan",
        "version": 1,
        "target": "osu",
        "ready": plan.issue is None,
        "issue": plan.issue,
        "issues": _plan_issues(plan),
        "policy": {
            "allow_static_bake": allow_static_bake,
            "allow_temporal_fit": False,
            "static_visibility_states": "exact_authored_windows_only",
        },
        "resources": resources.to_report(),
        "estimated_costs": dict(plan.costs) if plan.costs else None,
        "peak_concurrency": peak_activity(
            [
                (
                    *cast(
                        "tuple[Fraction, Fraction]",
                        row.exact_window or (scene_plan.scene.start_ms, scene_plan.scene.end_ms),
                    ),
                    f"{scene_plan.scene.id}/{row.id}",
                )
                for scene_plan in plan.scenes
                for row in scene_plan.scene.rects
            ]
        ),
        "source_image_alpha_inspection_pixels": sum(
            op.source_inspection_pixels for p in plan.scenes for op in p.operations
        ),
        "physical_estimates": [estimate.to_dict() for estimate in plan.estimates],
        "scenes": [
            {
                **p.to_dict(),
                **(
                    {
                        **(
                            {"covered_by_scope": covered[p.scene.id][0]} if not p.operations else {}
                        ),
                        "covered_by_scopes": covered[p.scene.id],
                        "scope_memberships": [
                            {
                                "scope_id": o["output_id"],
                                "source_indices": [
                                    m["index"] for m in o["members"] if m["scene_id"] == p.scene.id
                                ],
                            }
                            for o in outputs
                            if o["kind"] == "canvas_scope" and p.scene.id in o["source_scene_ids"]
                        ],
                    }
                    if p.scene.id in covered
                    else {}
                ),
            }
            for p in plan.scenes
        ],
        "outputs": outputs,
        "boundary_units": [
            {
                "scene_id": plan.scenes[u.scene_index].scene.id,
                "source_range": [u.first, u.end],
                "boundary_pixel_intervals": [list(b) for b in u.boundary_pixels]
                if u.boundary_pixels is not None
                else None,
                "proof": "complete_rectangle_support_one_reference_pixel_clearance"
                if u.interior
                else "independent_stage_clip_with_guarded_rect_boundary_pixels"
                if u.self_clipped and u.boundary_pixels is not None
                else "independent_stage_clip_with_unknown_boundary_support"
                if u.self_clipped
                else "required_canvas_clip_unproved",
                "windows": [{"start_ms": _exact(a), "end_ms": _exact(b)} for a, b in u.windows],
            }
            for u in plan.units
        ],
    }


def peak_activity(
    windows: Sequence[tuple[Fraction, Fraction, str]],
) -> dict[str, object]:
    """Report the busiest instant of a delivery and the sprites active there.

    Windows are half-open ``(start_ms, end_ms, owner)`` triples in exact
    milliseconds. At a shared boundary the incoming sprite replaces the
    outgoing one. Returns the peak count, the first instant that reaches it
    and the owners active there.
    """
    if not windows:
        return {"count": 0, "at_ms": 0, "sprites": []}
    changes: dict[Fraction, list[tuple[int, str]]] = {}
    for start, end, owner in windows:
        if end <= start:
            raise ValueError(f"Delivery window {owner!r} must have a positive lifetime")
        changes.setdefault(start, []).append((1, owner))
        changes.setdefault(end, []).append((-1, owner))
    active: list[str] = []
    peak = 0
    peak_at = Fraction(0)
    peak_owners: list[str] = []
    for time in sorted(changes):
        for change, owner in changes[time]:
            if change > 0:
                active.append(owner)
            else:
                active.remove(owner)
        if len(active) > peak:
            peak = len(active)
            peak_at = time
            peak_owners = sorted(active)
    return {"count": peak, "at_ms": _exact(peak_at), "sprites": peak_owners}


def _plan_issues(plan: OsuSetPlan) -> list[str]:
    """List all known refusals in one call.

    A scene-level error refuses the whole scene. Per-drawable refusals name the drawable.
    Operations repeat scene errors, so list each message once with its first owner.
    """
    entries: list[str] = []
    seen: set[str] = set()

    def add(text: str) -> None:
        if text and text not in seen:
            seen.add(text)
            entries.append(text)

    for scene_plan in plan.scenes:
        if scene_plan.scene_error:
            add(f"{scene_plan.scene.id}: {scene_plan.scene_error}")
        for op in scene_plan.operations:
            if (
                op.classification == "unsupported"
                and op.reason
                and op.reason != scene_plan.scene_error
            ):
                add(f"{scene_plan.scene.id}/{op.source_path}: {op.reason}")
    return entries


def plan_draw_set(
    resources: ValidatedSceneSet,
    project: JsonObject,
    *,
    directory: Path,
    allow_static_bake: bool = False,
) -> tuple[tuple[OsuScenePlan, ...], JsonObject]:
    """Classify the captured scenes and report estimated delivery work."""
    plan = _compile_set(
        resources, project, directory=directory, allow_static_bake=allow_static_bake
    )
    return plan.scenes, _set_report(plan, resources, allow_static_bake=allow_static_bake)


def prepare_draw_set(
    resources: ValidatedSceneSet,
    project: JsonObject,
    *,
    directory: Path,
    allow_static_bake: bool = False,
    sample: Callable[[str, Fraction], JsonObject] | None = None,
) -> tuple[list[PreparedOsuScene], JsonObject]:
    """Prepare storyboard commands and textures, then report their measured costs."""
    plan = _compile_set(
        resources, project, directory=directory, allow_static_bake=allow_static_bake
    )
    report = _set_report(plan, resources, allow_static_bake=allow_static_bake)
    if plan.issue:
        raise DrawOsuUnsupported(plan.issue)
    outputs: list[PreparedOsuScene] = []
    budget = OsuAssetBudget()
    for slot in plan.slots:
        if slot.scene_plan is not None:
            p = slot.scene_plan
            output = prepare_osu_scene(
                p,
                project,
                directory=directory,
                sample=_bind_sample(sample, p.scene.id) if sample is not None else None,
                budget=budget,
            )
            outputs.append(replace(output, source_scene_ids=(p.scene.id,)))
            continue
        captures = []
        for state_index, state in enumerate(slot.states):
            # Render each state once. Its visibility runs share the same PNG.
            captured, _ = prepare_canvas_scope(
                plan.scenes, state.scope, directory=directory, sample=sample, budget=budget
            )
            scene_ids = tuple(dict.fromkeys(m.scene_id for m in state.scope.members))
            for run_index, (start, end) in enumerate(state.runs):
                output = retime_canvas_scope(captured, start, end)
                output = replace(
                    output,
                    source_scene_ids=scene_ids,
                    bakes=tuple(
                        {
                            **r,
                            "state_index": state_index,
                            "capture_key": state.capture_key,
                            "capture_reused": run_index > 0,
                            "start_ms": _exact(start),
                            "end_ms": _exact(end),
                        }
                        for r in output.bakes
                    ),
                )
                if run_index:
                    budget.admit(output)
                captures.append((start, output))
        outputs.extend(output for _, output in sorted(captures, key=lambda pair: pair[0]))
    return outputs, {
        **report,
        "prepared_costs": budget.report(),
        "bakes": [
            {**({"scene_id": o.source_scene_ids[0]} if o.scope_id is None else {}), **r}
            for o in outputs
            for r in o.bakes
        ],
    }


PLAN_CACHE_SCHEMA = 1


def _plan_cache(directory: Path, signature: str, engine: object, static: bool) -> Path:
    key = hashlib.sha256(
        json.dumps(
            {
                "schema": PLAN_CACHE_SCHEMA,
                "signature": signature,
                "engine": engine,
                "allow_static_bake": static,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    return directory / ".cache" / "plan" / f"{key}.json"


def plan_osu(directory: Path, *, allow_static_bake: bool = False) -> JsonObject:
    """Compile the captured inputs and report how each drawable would export."""
    from beatwright.compiler.registry import export_build
    from beatwright.render.text_density import TextRasterTarget

    project, _ = load_project(directory)
    if "scene_build" not in project:
        raise ValueError("Target plans require declared Python scene entries. Use set-scenes first")
    with export_build(
        directory,
        raster_target=lambda p: TextRasterTarget.osu(*canvas_size(p)),
        include_timeline=False,
    ) as build:
        resources = build.draw_resources
        if resources is None or not resources.draws:
            raise ValueError("Target plans currently require shared-engine Python scenes")
        cache = _plan_cache(directory, build.inputs.signature, build.engine, allow_static_bake)
        if cache.is_file():
            report = cast(JsonObject, json.loads(cache.read_text(encoding="utf-8")))
        else:
            _, report = plan_draw_set(
                resources,
                build.project,
                directory=build.root,
                allow_static_bake=allow_static_bake,
            )
            cache.parent.mkdir(parents=True, exist_ok=True)
            temporary = cache.with_name(f".{cache.name}.{os.getpid()}.tmp")
            temporary.write_text(json.dumps(report, sort_keys=True), encoding="utf-8")
            os.replace(temporary, cache)
        build.assert_current()
        return {
            **report,
            "input_snapshot": {"id": build.inputs.signature, "build_id": build.id},
            "engine": build.engine,
        }
