"""Proof and preparation of the implicit ordered canvas-clip scope."""

from __future__ import annotations

import hashlib
import io
import json
import math
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from types import MappingProxyType
from typing import Self, cast

import resvg_py
from PIL import Image

from beatwright.model import JsonObject
from beatwright.model.composition import MAX_PASS_WORK_PIXELS, MAX_SURFACE_PIXELS
from beatwright.render.capture_cost import CaptureCost, check_sampled_capture, estimate_capture
from beatwright.render.composition_svg import MAX_SVG_CHARS
from beatwright.render.frames import admit_draw_frame_set, render_draw_frames_svg
from beatwright.runtime.scene import ValidatedDrawScene, drawable_bindings, open_native
from beatwright.targets.osu.bake import MAX_ASSET_BYTES, OsuAssetBudget, PreparedOsuScene
from beatwright.targets.osu.canvas import fit_native_svg
from beatwright.targets.osu.commands import (
    DrawOsuUnsupported,
    _command,
    _integer,
    _number,
    _opacity_commands,
)
from beatwright.targets.osu.scene_plan import MAX_STATIC_BAKE_PIXELS, OsuScenePlan, _static_slots


@dataclass(frozen=True, slots=True)
class SceneScopeProof:
    """Identify the source snapshot and which evaluator outputs are static."""

    digest: str
    plan_sha256: str
    raw_sha256: str
    raw_source: str
    instruction_count: int
    static_by_id: Mapping[str, bool]


def prove_scope_scenes(plans: Sequence[OsuScenePlan]) -> tuple[SceneScopeProof, ...]:
    """Compute immutable static-binding proofs once per compilation."""
    return tuple(
        SceneScopeProof(
            plan.scene.digest,
            plan.scene.plan_sha256,
            hashlib.sha256(plan.scene.raw.encode("utf-8")).hexdigest(),
            plan.scene.raw,
            len(json.loads(plan.scene.plan)["instructions"]),
            MappingProxyType(_static_slots(json.loads(plan.scene.plan)["instructions"])),
        )
        for plan in plans
    )


def _exact(value: Fraction) -> dict[str, str]:
    return {"numerator": str(value.numerator), "denominator": str(value.denominator)}


@dataclass(frozen=True, slots=True)
class CanvasMember:
    """A drawable selected for a canvas capture, with its time window and bindings."""

    scene_id: str
    scene_index: int
    index: int
    id: str
    source_path: tuple[str, ...]
    bindings: tuple[tuple[str, str], ...]
    window: tuple[Fraction, Fraction]

    def to_dict(self: Self) -> JsonObject:
        """Serialize the selected row and its exact visibility window."""
        return {
            "scene_id": self.scene_id,
            "scene_index": self.scene_index,
            "index": self.index,
            "id": self.id,
            "source_path": list(self.source_path),
            "bindings": [{"id": ref, "type": kind} for ref, kind in self.bindings],
            "start_ms": _exact(self.window[0]),
            "end_ms": _exact(self.window[1]),
        }


@dataclass(frozen=True, slots=True)
class CanvasPass:
    """An isolation pass included in a capture scope."""

    scene_id: str
    scene_index: int
    id: str
    source_path: tuple[str, ...]
    first: int
    end: int
    parent_id: str | None
    bounds: tuple[tuple[str, int], ...]

    def to_dict(self: Self) -> JsonObject:
        """Serialize a captured pass's ancestry, row range, and bounds."""
        return {
            "scene_id": self.scene_id,
            "scene_index": self.scene_index,
            "id": self.id,
            "source_path": list(self.source_path),
            "first": self.first,
            "end": self.end,
            "parent_id": self.parent_id,
            "bounds": dict(self.bounds),
        }


@dataclass(frozen=True, slots=True)
class CanvasScope:
    """The rows, passes, time interval, and budget for one clipped capture."""

    scope_id: str
    proof: str
    members: tuple[CanvasMember, ...]
    passes: tuple[CanvasPass, ...]
    start_ms: Fraction
    end_ms: Fraction
    projection: tuple[tuple[str, object], ...]
    peak: int
    work: int
    area: int
    selection: tuple[tuple[int, int], ...]
    capture_cost: CaptureCost

    def to_report(self: Self) -> JsonObject:
        """Report the exact rows and resources covered by a canvas capture."""
        return {
            "scope_id": self.scope_id,
            "proof": self.proof,
            "members": [m.to_dict() for m in self.members],
            "passes": [p.to_dict() for p in self.passes],
            "start_ms": _exact(self.start_ms),
            "end_ms": _exact(self.end_ms),
            "projection": dict(self.projection),
            "peak": self.peak,
            "work": self.work,
            "area": self.area,
            "capture_cost": self.capture_cost.to_dict(),
        }


def plan_canvas_scope(
    plans: Sequence[OsuScenePlan],
    *,
    allow_static_bake: bool,
    selection: Sequence[tuple[int, int]] | None = None,
    window: tuple[Fraction, Fraction] | None = None,
    scope_id: str = "implicit_canvas_clip",
    scene_proofs: Sequence[SceneScopeProof] | None = None,
) -> CanvasScope:
    """Prove the complete set constant, without factoring any member opacity."""
    if not 1 <= len(plans) <= 4:
        raise DrawOsuUnsupported("osu! target planning requires one to four scenes")
    if not allow_static_bake:
        raise DrawOsuUnsupported("Shared canvas clip needs a bounded raster. Omit --direct-only")
    if scene_proofs is None:
        scene_proofs = prove_scope_scenes(plans)
    if len(scene_proofs) != len(plans) or any(
        not isinstance(proof, SceneScopeProof)
        or (proof.digest, proof.plan_sha256) != (plan.scene.digest, plan.scene.plan_sha256)
        or proof.raw_source != plan.scene.raw
        for plan, proof in zip(plans, scene_proofs, strict=True)
    ):
        raise DrawOsuUnsupported("Shared canvas clip scene proof does not match captured scene")
    projection = dict(plans[0].projection)
    width = int(cast("int", projection["reference_width"]))
    height = int(cast("int", projection["reference_height"]))
    area = width * height
    members: list[CanvasMember] = []
    passes: list[CanvasPass] = []
    windows: list[tuple[Fraction, Fraction]] = []
    if selection is None:
        selected = tuple(
            (si, ri) for si, plan in enumerate(plans) for ri in range(len(plan.scene.rects))
        )
    else:
        selected = tuple(selection)
        if selected != tuple(sorted(set(selected))) or any(
            type(si) is not int
            or type(ri) is not int
            or si < 0
            or si >= len(plans)
            or ri < 0
            or ri >= len(plans[si].scene.rects)
            for si, ri in selected
        ):
            raise DrawOsuUnsupported(
                "Shared canvas clip selection must be ordered valid row indices"
            )
    selected_set = set(selected)
    if window is not None:
        start, end = window
        if not isinstance(start, Fraction) or not isinstance(end, Fraction) or start >= end:
            raise DrawOsuUnsupported("Shared canvas clip requires a nonempty exact interval")
        _integer(start, "Shared canvas clip start")
        _integer(end, "Shared canvas clip end")
    for si, plan in enumerate(plans):
        scene = plan.scene
        if plan.scene_error:
            raise DrawOsuUnsupported(plan.scene_error)
        if dict(plan.projection) != projection:
            raise DrawOsuUnsupported("Scene projections differ in shared canvas clip")
        static = scene_proofs[si].static_by_id
        for index, row in enumerate(scene.rects):
            row_window = cast(
                "tuple[Fraction, Fraction]",
                row.exact_window
                if row.exact_window is not None
                else (scene.start_ms, scene.end_ms),
            )
            windows.append(row_window)
            if window is not None:
                active = row_window[0] <= start and end <= row_window[1]
                if (si, index) in selected_set and not active:
                    raise DrawOsuUnsupported(
                        f"Shared canvas clip for {scene.id}/{row.id} is not active throughout "
                        f"interval [{start}, {end})"
                    )
            if (si, index) not in selected_set:
                continue
            for ref, kind in drawable_bindings(row):
                if not static.get(ref.id):
                    raise DrawOsuUnsupported(
                        f"Shared canvas clip for {scene.id}/{row.id} has varying {kind} {ref.id!r} "
                        f"in interval {window}. "
                        "Use a constant authored variant or video"
                    )
            members.append(
                CanvasMember(
                    scene.id,
                    si,
                    index,
                    row.id,
                    tuple(getattr(row, "source_path", (row.id,))),
                    tuple((ref.id, kind) for ref, kind in drawable_bindings(row)),
                    row_window,
                )
            )
        scene_passes = scene.composition.passes if scene.composition else ()
        for p in scene_passes:
            overlap = [i for i in range(p.first, p.end) if (si, i) in selected_set]
            if not overlap:
                continue
            if window is not None:
                for i in range(p.first, p.end):
                    child = scene.rects[i]
                    child_window = cast(
                        "tuple[Fraction, Fraction]",
                        child.exact_window
                        if child.exact_window is not None
                        else (scene.start_ms, scene.end_ms),
                    )
                    active = child_window[0] <= start and end <= child_window[1]
                    absent = child_window[1] <= start or end <= child_window[0]
                    if not (active or absent):
                        raise DrawOsuUnsupported(
                            "Shared canvas clip pass crosses a visibility event"
                        )
                    if active and (si, i) not in selected_set:
                        raise DrawOsuUnsupported(
                            "Shared canvas clip would split an active isolated pass"
                        )
            if not static.get(p.opacity_ref.id):
                raise DrawOsuUnsupported(
                    f"Shared canvas clip for {scene.id}/{p.id} has varying isolated opacity "
                    f"in interval {window}. "
                    "Use a constant authored variant or video"
                )
            passes.append(
                CanvasPass(
                    scene.id,
                    si,
                    p.id,
                    tuple(p.source_path),
                    p.first,
                    p.end,
                    p.parent_id,
                    tuple(p.to_dict()["bounds"].items()),
                )
            )
    if window is None and (not windows or any(w != windows[0] for w in windows)):
        raise DrawOsuUnsupported(
            "Shared canvas clip requires one common exact visibility window. Use a constant authored variant or video"
        )
    if window is None:
        start, end = Fraction(windows[0][0]), Fraction(windows[0][1])
    _integer(start, "Shared canvas clip start")
    _integer(end, "Shared canvas clip end")
    cost = estimate_capture(
        tuple(p.scene for p in plans),
        selected,
        start,
        width=width,
        height=height,
        instruction_counts=tuple(p.instruction_count for p in scene_proofs),
        fitted_viewport=projection["scale"] != 1
        or bool(projection["offset_x"] or projection["offset_y"]),
    )
    work, peak = cost.raster_work_pixels, cost.peak_surface_pixels
    if (
        area > MAX_STATIC_BAKE_PIXELS
        or plans[0].scene.canvas_width * plans[0].scene.canvas_height > MAX_STATIC_BAKE_PIXELS
    ):
        raise DrawOsuUnsupported("Shared canvas clip exceeds the 4 Mi-pixel raster limit")
    if peak > MAX_SURFACE_PIXELS or work > MAX_PASS_WORK_PIXELS:
        resource, required, limit = (
            ("surface pixels", peak, MAX_SURFACE_PIXELS)
            if peak > MAX_SURFACE_PIXELS
            else ("raster work pixels", work, MAX_PASS_WORK_PIXELS)
        )
        raise DrawOsuUnsupported(
            "Shared canvas clip exceeds 16 Mi-pixel peak or 32 Mi-pixel work. "
            f"{resource} required {required}, limit {limit}, phase capture admission, "
            f"scope {scope_id!r}, selection {selected!r}"
        )
    return CanvasScope(
        scope_id,
        "complete_set_structural_time_invariance"
        if window is None
        else "selected_interval_structural_time_invariance",
        tuple(members),
        tuple(passes),
        start,
        end,
        tuple(projection.items()),
        peak,
        work,
        area,
        selected,
        cost,
    )


def prepare_canvas_scope(
    plans: Sequence[OsuScenePlan],
    scope: CanvasScope,
    *,
    directory: Path,
    sample: Callable[[str, Fraction], JsonObject] | None = None,
    budget: OsuAssetBudget | None = None,
) -> tuple[PreparedOsuScene, dict[str, int]]:
    """Capture the selected rows on the fitted viewport and emit a storyboard sprite."""
    projection = dict(scope.projection)
    scene = plans[0].scene
    width, height = scene.canvas_width, scene.canvas_height
    ow = int(cast("int", projection["reference_width"]))
    oh = int(cast("int", projection["reference_height"]))
    with ExitStack() as stack:
        frames = []
        for si, plan in enumerate(plans):
            scene = plan.scene
            indices = [ri for sj, ri in scope.selection if sj == si]
            if not indices:
                empty: JsonObject = {"drawables": [], "passes": []}
                if scene.composition:
                    empty["composition_profile"] = scene.composition.profile
                frames.append(empty)
                continue
            get = (
                (lambda t, scene_id=scene.id: sample(scene_id, t))
                if sample
                else stack.enter_context(_session(scene))
            )
            frame = get(scope.start_ms)
            active_indices = [
                i
                for i, row in enumerate(scene.rects)
                if (lambda window: window[0] <= scope.start_ms < window[1])(
                    cast(
                        "tuple[Fraction, Fraction]",
                        row.exact_window
                        if row.exact_window is not None
                        else (scene.start_ms, scene.end_ms),
                    )
                )
            ]
            if [row["id"] for row in frame["drawables"]] != [
                scene.rects[i].id for i in active_indices
            ]:
                raise DrawOsuUnsupported(
                    "Shared canvas clip sample does not contain the complete ordered active scene"
                )
            active = frame["drawables"]
            selected_positions = [active_indices.index(i) for i in indices]
            selected_set = set(selected_positions)
            passes = []
            for p in frame.get("passes", ()):
                covered = set(range(p["first"], p["end"]))
                overlap = covered & selected_set
                if not overlap:
                    continue
                if overlap != covered:
                    raise DrawOsuUnsupported(
                        "Shared canvas clip would split an active isolated pass"
                    )
                positions = [selected_positions.index(i) for i in sorted(overlap)]
                passes.append({**p, "first": positions[0], "end": positions[-1] + 1})
            retained = {p["id"] for p in passes}
            if any(
                p.get("parent_id") is not None and p["parent_id"] not in retained for p in passes
            ):
                raise DrawOsuUnsupported("Shared canvas clip would discard an enclosing pass")
            frames.append(
                {**frame, "drawables": [active[i] for i in selected_positions], "passes": passes}
            )
        fitted = projection["scale"] != 1 or bool(projection["offset_x"] or projection["offset_y"])
        actual = admit_draw_frame_set(
            width, height, frames, output_width=ow, output_height=oh, fitted_viewport=fitted
        )
        check_sampled_capture(actual, scope.capture_cost)
        svg = render_draw_frames_svg(
            width,
            height,
            frames,
            directory=directory,
            pixel_scale=float(cast("float", projection["scale"])),
            transparent=True,
        )
        svg = fit_native_svg(svg, projection, transparent=True)
        if len(svg) > MAX_SVG_CHARS:
            raise DrawOsuUnsupported("Shared canvas clip SVG exceeds 64 MiB serialized output")
        png = resvg_py.svg_to_bytes(svg_string=svg, skip_system_fonts=True)
    if len(png) > MAX_ASSET_BYTES:
        raise DrawOsuUnsupported("Shared canvas clip PNG exceeds 32 MiB")
    with Image.open(io.BytesIO(png)) as source:
        if source.size != (ow, oh):
            raise DrawOsuUnsupported("Shared canvas clip raster dimensions differ from its plan")
        rgba = source.convert("RGBA")
    box = rgba.getchannel("A").getbbox() or (0, 0, 1, 1)
    output = io.BytesIO()
    rgba.crop(box).save(output, format="PNG", optimize=False, compress_level=9)
    data = output.getvalue()
    if len(data) > MAX_ASSET_BYTES:
        raise DrawOsuUnsupported("Shared canvas clip cropped PNG exceeds 32 MiB")
    digest = hashlib.sha256(data).hexdigest()
    path = f"sb/{digest}.png"
    left, top, right, bottom = box
    scale = 480 / 540
    px, py = 320 + ((left + right) / 2 - 480) * scale, (top + bottom) / 2 * scale
    if not all(math.isfinite(v) for v in (px, py, scale)):
        raise DrawOsuUnsupported("Nonfinite shared canvas clip projection")
    start, end = int(scope.start_ms), int(scope.end_ms)
    lines = [
        f'Sprite,Foreground,Centre,"{path}",{_number(px)},{_number(py)}',
        _command("M", start, start, px, py),
        _command("V", start, start, scale, scale),
        *_opacity_commands(None, start, end),
    ]
    record = {
        "scope_id": scope.scope_id,
        "proof": scope.proof,
        "members": [m.to_dict() for m in scope.members],
        "passes": [p.to_dict() for p in scope.passes],
        "asset": path,
        "sha256": digest,
        "encoded_bytes": len(data),
        "crop": list(box),
        "raster_resolution": [ow, oh],
        "registration": "target_reference_stage_pixels_v2",
        "outer_opacity": None,
    }
    result = PreparedOsuScene(
        tuple(lines),
        ((path, data),),
        len(lines) - 1,
        (record,),
        scope.scope_id,
        tuple(plan.scene.id for plan in plans),
    )
    budget = budget if budget is not None else OsuAssetBudget()
    budget.admit(result)
    return result, budget.report()


def retime_canvas_scope(
    output: PreparedOsuScene, start: Fraction, end: Fraction
) -> PreparedOsuScene:
    """Reuse a captured image for another proved finite visibility interval."""
    first = _integer(start, "Shared canvas clip start")
    last = _integer(end, "Shared canvas clip end")
    if first >= last:
        raise DrawOsuUnsupported("Shared canvas clip requires a nonempty interval")
    commands = []
    for line in output.lines[1:3]:
        fields = line.split(",")
        fields[2:4] = [str(first), str(first)]
        commands.append(",".join(fields))
    lines = (output.lines[0], *commands, *_opacity_commands(None, first, last))
    return PreparedOsuScene(
        lines,
        output.assets,
        len(lines) - 1,
        output.bakes,
        output.scope_id,
        output.source_scene_ids,
    )


@contextmanager
def _session(scene: ValidatedDrawScene) -> Iterator[Callable[[Fraction], JsonObject]]:
    session = open_native(scene)
    try:
        yield session.sample
    finally:
        session.close()
