"""Immutable ordered outputs and conservative canvas-boundary conflict proofs."""

from __future__ import annotations

import json
import math
import struct
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Self, cast

from beatwright.model import JsonObject
from beatwright.runtime.scene import AffineDrawable, ValidatedDrawScene
from beatwright.runtime.visibility import VisibilitySweep
from beatwright.targets.osu.bake import PhysicalOutputEstimate
from beatwright.targets.osu.clip import CanvasScope
from beatwright.targets.osu.commands import DrawOsuUnsupported, _plan_tracks
from beatwright.targets.osu.group_motion import HeldGroupMotion, prove_group_motion
from beatwright.targets.osu.motion import DirectLeafMotion, MotionProof, inside_canvas
from beatwright.targets.osu.scene_plan import OsuScenePlan, _static_slots

MAX_CONFLICT_TESTS = 131072
MAX_RECT_SUPPORT_COMPONENT = 16384


type _BoundaryPixels = tuple[tuple[str, int, int, int], ...]


@dataclass(frozen=True, slots=True)
class SourceUnit:
    """A drawable range and its visibility windows, with proof of viewport coverage."""

    scene_index: int
    first: int
    end: int
    windows: tuple[tuple[Fraction, Fraction], ...]
    interior: bool
    self_clipped: bool
    boundary_pixels: tuple[tuple[str, int, int, int], ...] | None = None
    motion: DirectLeafMotion | HeldGroupMotion | None = None


@dataclass(frozen=True, slots=True)
class ScopeState:
    """A canvas capture and the intervals where it can be reused."""

    scope: CanvasScope
    capture_key: str
    runs: tuple[tuple[Fraction, Fraction], ...]


@dataclass(frozen=True, slots=True)
class TargetSlot:
    """One fixed position in the global declaration order."""

    scene_plan: OsuScenePlan | None = None
    states: tuple[ScopeState, ...] = ()
    sweep: VisibilitySweep | None = None

    def __post_init__(self: Self) -> None:
        if (self.scene_plan is not None) == bool(self.states):
            raise ValueError("Target slot requires exactly one independent plan or capture states")
        if bool(self.states) != (self.sweep is not None):
            raise ValueError("Capture states require an exact visibility sweep")


@dataclass(frozen=True, slots=True)
class OsuSetPlan:
    """Ordered delivery slots, capture estimates, and any admission refusal."""

    scenes: tuple[OsuScenePlan, ...]
    slots: tuple[TargetSlot, ...]
    costs: tuple[tuple[str, int], ...]
    conflict_tests: int
    issue: str | None = None
    units: tuple[SourceUnit, ...] = ()
    estimates: tuple[PhysicalOutputEstimate, ...] = ()


def _translation_rect_positions(scene: ValidatedDrawScene) -> dict[int, tuple[float, float]]:
    """Recognize identity linear maps without introducing a matrix evaluator.

    Only literal position, zero pivot/angle/shear and unit scale are admitted.
    Images/text and every unrecognized map remain unknown. Pass crops can only
    reduce this rectangle support. This proof is for already clipped captures,
    not a new direct affine command or moving-texture proof.
    """
    slots = json.loads(scene.plan)["instructions"]
    by_id = {node["id"]: node for node in slots}

    def literal(node: JsonObject, kind: str, fields: tuple[str, ...]) -> tuple[float, ...]:
        if node["op"] != "constant_v1" or node["constant"].get("type") != kind:
            raise ValueError("Not a literal")
        values = tuple(
            struct.unpack(">d", bytes.fromhex(node["constant"][name]))[0] for name in fields
        )
        if not all(math.isfinite(v) for v in values):
            raise ValueError("Nonfinite literal")
        return values

    positions = {}
    for index, row in enumerate(scene.rects):
        if not isinstance(row, AffineDrawable) or row.kind != "rect":
            continue
        node = by_id[row.map_ref.id]
        if node["op"] != "affine_components_v1":
            continue
        operands = {arg["address"]: slots[arg["slot"]] for arg in node["operands"]}
        try:
            x, y = literal(operands["position"], "vec2", ("x", "y"))
            if (
                literal(operands["pivot"], "vec2", ("x", "y")) != (0, 0)
                or literal(operands["angle"], "angle", ("radians",)) != (0,)
                or literal(operands["shear"], "vec2", ("x", "y")) != (0, 0)
                or literal(operands["scale"], "vec2", ("x", "y")) != (1, 1)
            ):
                continue
            positions[index] = (x, y)
        except KeyError, ValueError, TypeError:
            continue
    return positions


def _boundary_pixels(
    scene: ValidatedDrawScene,
    positions: Mapping[int, tuple[float, float]],
    first: int,
    end: int,
    fit: Fraction,
) -> _BoundaryPixels | None:
    """Guarded boundary pixel intervals for already clipped literal rectangles.

    Within the bounded 16k logical/projected component envelope, resvg filled-
    rect antialiasing, binary32 geometry and fixed-grid crop registration fit
    inside the neighboring-pixel guard. Huge cancelling coordinates remain
    unknown. This is an enclosure,
    not a certified numerical error for arbitrary target texture filtering.
    Unknown maps stay None, distinct from proved empty support.
    """
    if any(i not in positions for i in range(first, end)):
        return None
    dx, dy = (960 - scene.canvas_width * fit) / 2, (540 - scene.canvas_height * fit) / 2
    boxes = []
    for i in range(first, end):
        row = scene.rects[i]
        x, y = map(Fraction, positions[i])
        components = (x, y, Fraction(row.width), Fraction(row.height))
        if any(
            abs(v) > MAX_RECT_SUPPORT_COMPONENT or abs(v * fit) > MAX_RECT_SUPPORT_COMPONENT
            for v in components
        ):
            return None
        hw, hh = Fraction(row.width) / 2, Fraction(row.height) / 2
        boxes.append(
            (
                math.floor((x - hw) * fit + dx) - 1,
                math.floor((y - hh) * fit + dy) - 1,
                math.ceil((x + hw) * fit + dx) + 1,
                math.ceil((y + hh) * fit + dy) + 1,
            )
        )
    footprints = []
    for axis, edge in (("x", dx), ("x", 960 - dx), ("y", dy), ("y", 540 - dy)):
        if edge.denominator == 1:
            continue
        pixel = math.floor(edge)
        ranges = []
        for left, top, right, bottom in boxes:
            lo, hi, begin, finish = (
                (left, right, top, bottom) if axis == "x" else (top, bottom, left, right)
            )
            begin, finish = max(0, begin), min(540 if axis == "x" else 960, finish)
            if lo <= pixel < hi and begin < finish:
                ranges.append((begin, finish))
        if ranges:
            footprints.append((axis, pixel, min(a for a, _ in ranges), max(b for _, b in ranges)))
    return tuple(footprints)


def _separate_boundary_pixels(
    first: _BoundaryPixels | None, second: _BoundaryPixels | None
) -> bool:
    if first == () or second == ():
        return True
    if first is None or second is None:
        return False
    return not any(
        a == c and p == q and max(lo, start) < min(hi, end)
        for a, p, lo, hi in first
        for c, q, start, end in second
    )


def source_units(
    scenes: Sequence[ValidatedDrawScene], projection: JsonObject
) -> tuple[SourceUnit, ...]:
    """Prove legacy clearance over the full track and mark unproved support unknown.

    The one-stage-pixel clearance includes direct serialization and filtering guard space.
    Sampled affine maps cannot prove an analytic enclosure.
    """
    fit = min(Fraction(960, projection["source_width"]), Fraction(540, projection["source_height"]))
    margin = 1 / fit
    units = []
    for scene_index, scene in enumerate(scenes):
        interior = set()
        positions = {}
        if scene.version in (1, 2):
            row_indices = {row.id: i for i, row in enumerate(scene.rects)}
            try:
                for row, x, y, *_ in _plan_tracks(scene, refusals={}):
                    if all(
                        Fraction(v) - Fraction(size) / 2 >= margin
                        and Fraction(v) + Fraction(size) / 2 <= extent - margin
                        for track, size, extent in (
                            (x, row.width, scene.canvas_width),
                            (y, row.height, scene.canvas_height),
                        )
                        for v in track.values
                    ):
                        interior.add(row_indices[row.id])
            except ValueError, OSError:
                pass
        elif scene.composition is not None:
            positions = _translation_rect_positions(scene)
            for index, (left_edge, top_edge) in positions.items():
                positioned = scene.rects[index]
                if all(
                    Fraction(value) - Fraction(size) / 2 >= margin
                    and Fraction(value) + Fraction(size) / 2 <= extent - margin
                    for value, size, extent in (
                        (left_edge, positioned.width, scene.canvas_width),
                        (top_edge, positioned.height, scene.canvas_height),
                    )
                ):
                    interior.add(index)
        graph = json.loads(scene.plan) if scene.composition else None
        motion_context = MotionProof(graph) if graph is not None else None
        static = _static_slots(graph["instructions"]) if graph is not None else {}
        top = (
            {p.first: p for p in scene.composition.passes if p.parent_id is None}
            if scene.composition
            else {}
        )
        first = 0
        while first < len(scene.rects):
            group = top.get(first)
            end = group.end if group else first + 1
            windows = cast(
                "tuple[tuple[Fraction, Fraction], ...]",
                tuple(
                    sorted(
                        {
                            row.exact_window or (scene.start_ms, scene.end_ms)
                            for row in scene.rects[first:end]
                        }
                    )
                ),
            )
            motion = None
            if motion_context is not None and any(
                isinstance(window_row, AffineDrawable) and not static.get(window_row.map_ref.id)
                for window_row in scene.rects[first:end]
            ):
                try:
                    single = scene.rects[first]
                    candidate = (
                        prove_group_motion(scene, group, motion_context, static, projection)
                        if group
                        else motion_context.prove(cast("AffineDrawable", single))
                    )
                    if isinstance(candidate, HeldGroupMotion) or inside_canvas(
                        scene, candidate, projection
                    ):
                        motion = candidate
                        interior.update(range(first, end))
                except ValueError, OSError:
                    pass
            units.append(
                SourceUnit(
                    scene_index,
                    first,
                    end,
                    windows,
                    all(i in interior for i in range(first, end)),
                    scene.composition is not None,
                    _boundary_pixels(scene, positions, first, end, fit)
                    if scene.composition
                    else None,
                    motion,
                )
            )
            first = end
    return tuple(units)


def conflict_spans(
    units: Sequence[SourceUnit], *, clip_boundary: bool = True
) -> tuple[tuple[tuple[int, int], ...], int]:
    """Return the smallest fixed contiguous hulls of possible clip conflicts.

    Unknown boundary footprints intersect conservatively. Temporal disjointness
    is exact. A direct border unit needs correction even when visible alone.
    """
    seeds = []
    tests = 0
    for index, unit in enumerate(units):
        if len(unit.windows) > 1:
            seeds.append((index, index + 1))
        if not clip_boundary or unit.interior:
            continue
        if not unit.self_clipped:
            seeds.append((index, index + 1))
        for other_index in range(index + 1, len(units)):
            other = units[other_index]
            if other.interior:
                continue
            tests += 1
            if tests > MAX_CONFLICT_TESTS:
                raise DrawOsuUnsupported(
                    f"canvas conflict tests required {tests}, limit {MAX_CONFLICT_TESTS}, phase boundary support"
                )
            if _separate_boundary_pixels(unit.boundary_pixels, other.boundary_pixels):
                continue
            overlap = False
            for a, b in unit.windows:
                for c, d in other.windows:
                    tests += 1
                    if tests > MAX_CONFLICT_TESTS:
                        raise DrawOsuUnsupported(
                            f"canvas conflict tests required {tests}, limit {MAX_CONFLICT_TESTS}, phase boundary proof"
                        )
                    if max(a, c) < min(b, d):
                        overlap = True
                        break
                if overlap:
                    break
            if overlap:
                seeds.append((index, other_index + 1))
    spans: list[tuple[int, int]] = []
    for first, end in sorted(seeds):
        if spans and first < spans[-1][1]:
            spans[-1] = (spans[-1][0], max(end, spans[-1][1]))
        else:
            spans.append((first, end))
    return tuple(spans), tests


def fractional_canvas_edges(projection: JsonObject) -> bool:
    """Check whether the fitted canvas meets a fractional reference pixel."""
    fit = min(Fraction(960, projection["source_width"]), Fraction(540, projection["source_height"]))
    x = (960 - projection["source_width"] * fit) / 2
    y = (540 - projection["source_height"] * fit) / 2
    return any(v.denominator != 1 for v in (x, y, 960 - x, 540 - y))
