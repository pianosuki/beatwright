"""One registered rect-group capture with proved held stage-grid translations."""

from __future__ import annotations

import struct
from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Self, cast

from beatwright.model import JsonObject
from beatwright.model.composition import IsolationPass
from beatwright.render.composition_svg import RASTER_BACKEND
from beatwright.runtime.scene import AffineDrawable, ValidatedDrawScene
from beatwright.targets.osu.commands import DrawOsuUnsupported, _coordinate, _integer, _scalar

if TYPE_CHECKING:
    from beatwright.targets.osu.motion import MotionProof


MAX_MOTION_POSES = 256
MAX_PHASE_COORDINATE = 16384
MAX_MOTION_PROOF_WORK = 131072


@dataclass(frozen=True, slots=True)
class HeldPose:
    """An integer stage translation at an offset from the operation start."""

    offset_ms: int
    dx: int
    dy: int


@dataclass(frozen=True, slots=True)
class HeldGroupMotion:
    """Proved held translations and their canvas bounds for one group."""

    map_root: str
    position_root: str
    start: int
    end: int
    poses: tuple[HeldPose, ...]
    logical_bounds: tuple[Fraction, Fraction, Fraction, Fraction]
    reference_centers: tuple[tuple[int, Fraction, Fraction], ...]
    proof_work: int
    unique_pose_count: int

    def to_dict(self: Self) -> JsonObject:
        """Report held offsets, stage translations, and the proof cost."""
        from beatwright.runtime.scene import _rational

        return {
            "policy": "held_rect_translation_stage_grid_v1",
            "map_root": self.map_root,
            "position_root": self.position_root,
            "time_basis": "milliseconds_relative_to_operation_start",
            "poses": [
                {"offset_ms": p.offset_ms, "stage_dx": p.dx, "stage_dy": p.dy} for p in self.poses
            ],
            "logical_bounds": [_rational(v) for v in self.logical_bounds],
            "geometry_proof": "exact_dyadic_translation_intermediates_and_guarded_fixed_clips",
            "phase_grid_stage_pixels": "1/256",
            "backend": RASTER_BACKEND,
            "raster_error_bound": None,
            "temporal_sampling": None,
            "proof_work_units": self.proof_work,
            "unique_pose_count": self.unique_pose_count,
        }


def _phase(value: Fraction | float, *, logical: bool = False) -> Fraction:
    """Keep every tested intermediate exact in both binary64 and binary32."""
    value = Fraction(value)
    grid = 16 if logical else 256
    if abs(value) > MAX_PHASE_COORDINATE or (value * grid).denominator != 1:
        raise DrawOsuUnsupported(
            "Held motion requires bounded dyadic logical 1/16 and stage 1/256 coordinates"
        )
    if Fraction(struct.unpack(">f", struct.pack(">f", float(value)))[0]) != value:
        raise DrawOsuUnsupported("Held motion has an inexact binary32 transform intermediate")
    return value


def prove_group_motion(
    scene: ValidatedDrawScene,
    group: IsolationPass,
    proof: MotionProof,
    static: Mapping[str, bool],
    projection: JsonObject,
) -> HeldGroupMotion:
    """Recognize an actual common translation factor, never matching sample values."""
    rows: list[AffineDrawable] = []
    for member in scene.rects[group.first : group.end]:
        if not isinstance(member, AffineDrawable) or member.kind != "rect":
            raise DrawOsuUnsupported(
                "Held group motion currently requires filled rectangle geometry"
            )
        rows.append(member)
    if not rows:
        raise DrawOsuUnsupported("Held group motion requires at least one member")
    windows = [cast("tuple[Fraction, Fraction]", row.exact_window) for row in rows]
    start, end = windows[0]
    if any(window != (start, end) for window in windows):
        raise DrawOsuUnsupported("Held group motion requires one common authored visibility window")
    first, last = _integer(start, "Held motion start"), _integer(end, "Held motion end")
    fit = min(Fraction(960, scene.canvas_width), Fraction(540, scene.canvas_height))
    dx, dy = (960 - scene.canvas_width * fit) / 2, (540 - scene.canvas_height * fit) / 2
    if fit.denominator & (fit.denominator - 1) or Fraction(projection["scale"]) != fit:
        raise DrawOsuUnsupported("Held motion requires an exactly representable dyadic canvas fit")
    if Fraction(projection["offset_x"]) != dx or Fraction(projection["offset_y"]) != dy:
        raise DrawOsuUnsupported("Held motion fit offsets differ from the held projection")
    for v in (fit, dx, dy, scene.canvas_width * fit, scene.canvas_height * fit):
        _phase(v)
    chains = []

    def chain(node: JsonObject, depth: int = 0) -> tuple[tuple[str, JsonObject], ...]:
        proof.alpha.admit(depth)
        if node["op"] == "affine_compose_v1":
            args = proof.operands(node, ("parent", "child"))
            return (*chain(args["parent"], depth + 1), *chain(args["child"], depth + 1))
        if node["op"] != "affine_components_v1":
            raise DrawOsuUnsupported("Held motion requires an elementary translation factor")
        args = proof.operands(node, ("position", "pivot", "angle", "shear", "scale"))

        def literal(name: str) -> JsonObject:
            value = args[name]
            if value["op"] != "constant_v1":
                raise DrawOsuUnsupported("Held motion requires a fixed identity linear basis")
            return cast("JsonObject", value["constant"])

        if (
            tuple(_coordinate(literal("pivot"), a) for a in ("x", "y")) != (0, 0)
            or tuple(_coordinate(literal("shear"), a) for a in ("x", "y")) != (0, 0)
            or tuple(_coordinate(literal("scale"), a) for a in ("x", "y")) != (1, 1)
            or _scalar({"type": "scalar", "bits": literal("angle")["radians"]}) != 0
        ):
            raise DrawOsuUnsupported("Held motion requires zero pivot/angle/shear and unit scale")
        return ((node["id"], args["position"]),)

    root = None
    for row in rows:
        components = chain(proof.nodes[row.map_ref.id])
        dynamic = [(node_id, pos) for node_id, pos in components if not static.get(pos["id"])]
        if len(dynamic) != 1:
            raise DrawOsuUnsupported(
                "Held motion requires exactly one shared translating map per member"
            )
        candidate = dynamic[0]
        if root is not None and root[0] != candidate[0]:
            raise DrawOsuUnsupported(
                "Held motion members do not share one structural translation factor"
            )
        root = candidate
        for _, residual in components:
            if residual["id"] != root[1]["id"] and residual["op"] != "constant_v1":
                raise DrawOsuUnsupported("Held motion residual translations must be literal")
        chains.append(components)
    if root is None:
        raise DrawOsuUnsupported("Held motion requires one shared translating map")
    x, y = proof.position(root[1]["id"], first, last)
    if any(a != b for track in (x, y) for a, b, _, _ in track.segments):
        raise DrawOsuUnsupported(
            "Continuous captured-group translation needs a separately qualified filtering fit"
        )
    events = sorted({0, *(a for track in (x, y) for a, _, _, _ in track.segments)})
    if len(events) > MAX_MOTION_POSES:
        raise DrawOsuUnsupported(
            f"Held motion poses required {len(events)}, limit {MAX_MOTION_POSES}"
        )
    if not x.segments and not y.segments:
        raise DrawOsuUnsupported("Held motion requires an authored translation change")

    changes: tuple[dict[int, float], ...] = tuple(
        {a: last for a, _, _, last in track.segments} for track in (x, y)
    )
    current: list[float] = [x.default, y.default]
    positions: list[tuple[int, tuple[Fraction, ...]]] = []
    for at in events:
        for axis in range(2):
            current[axis] = changes[axis].get(at, current[axis])
        positions.append((at, tuple(_phase(v, logical=True) for v in current)))
    unique = {position for _, position in positions}
    origin = positions[0][1]
    poses: list[HeldPose] = []
    centers: list[tuple[int, Fraction, Fraction]] = []
    composition = scene.composition
    if composition is None:
        raise DrawOsuUnsupported("Held group motion requires a composition profile")
    passes = composition.passes
    proof_work = len(events) + len(unique) * sum(len(c) + 2 + len(passes) for c in chains)
    if proof_work > MAX_MOTION_PROOF_WORK:
        raise DrawOsuUnsupported(
            f"Held motion proof work required {proof_work}, limit {MAX_MOTION_PROOF_WORK}"
        )
    clips_by_row = tuple(
        (
            (0, 0, scene.canvas_width, scene.canvas_height),
            *(
                (p.bounds.x, p.bounds.y, p.bounds.x + p.bounds.width, p.bounds.y + p.bounds.height)
                for p in passes
                if p.first <= group.first + i < p.end
            ),
        )
        for i in range(len(rows))
    )
    bounds: tuple[Fraction, Fraction, Fraction, Fraction] | None = None
    checked: set[tuple[Fraction, ...]] = set()
    for at, position in positions:
        shift = tuple((v - initial) * fit for v, initial in zip(position, origin, strict=True))
        if any(v.denominator != 1 for v in shift):
            raise DrawOsuUnsupported(
                "Held motion displacement must be an exact integer stage pixel. No snapping is applied"
            )
        pose = HeldPose(at, int(shift[0]), int(shift[1]))
        if not poses or (pose.dx, pose.dy) != (poses[-1].dx, poses[-1].dy):
            poses.append(pose)
        if position in checked:
            continue
        checked.add(position)
        for local_index, (row, components) in enumerate(zip(rows, chains, strict=True)):
            # These are translation-only matrices. The bounded dyadic closure
            # makes every left-associated addition exact, independent of grouping.
            cx = cy = Fraction(0)
            for _, pos in components:
                px, py = (
                    position
                    if pos["id"] == root[1]["id"]
                    else tuple(
                        _phase(_coordinate(pos["constant"], axis), logical=True)
                        for axis in ("x", "y")
                    )
                )
                cx, cy = _phase(cx + px, logical=True), _phase(cy + py, logical=True)
                for q in (cx * fit, cy * fit, cx * fit + dx, cy * fit + dy):
                    _phase(q)
            hw, hh = (
                _phase(Fraction(row.width) / 2, logical=True),
                _phase(Fraction(row.height) / 2, logical=True),
            )
            for q in (hw * fit, hh * fit):
                _phase(q)
            x0, y0, x1, y1 = (_phase(v, logical=True) for v in (cx - hw, cy - hh, cx + hw, cy + hh))
            box = (x0, y0, x1, y1)
            for q in (box[0] * fit + dx, box[1] * fit + dy, box[2] * fit + dx, box[3] * fit + dy):
                _phase(q)
            margin = 1 / fit
            index = group.first + local_index
            clips = clips_by_row[local_index]
            if any(
                not (
                    left + margin <= box[0] <= box[2] <= right - margin
                    and top + margin <= box[1] <= box[3] <= bottom - margin
                )
                for left, top, right, bottom in clips
            ):
                raise DrawOsuUnsupported(
                    "Held motion guarded support reaches a fixed viewport or isolated-pass clip"
                )
            bounds = (
                box
                if bounds is None
                else (
                    min(bounds[0], box[0]),
                    min(bounds[1], box[1]),
                    max(bounds[2], box[2]),
                    max(bounds[3], box[3]),
                )
            )
            if at == 0:
                centers.append((index, cx, cy))
    if bounds is None:
        raise DrawOsuUnsupported("Held motion proof produced no logical bounds")
    return HeldGroupMotion(
        root[0],
        root[1]["id"],
        first,
        last,
        tuple(poses),
        bounds,
        tuple(centers),
        proof_work,
        len(unique),
    )


def check_reference_frame(
    motion: HeldGroupMotion, scene: ValidatedDrawScene, frame: JsonObject
) -> None:
    """Verify the authoritative native witness before admitting its raster input."""
    rows = {row["id"]: row for row in frame["drawables"]}
    for index, x, y in motion.reference_centers:
        row = rows.get(scene.rects[index].id)
        expected = {"a": 1, "b": 0, "c": 0, "d": 1, "tx": float(x), "ty": float(y)}
        if row is None or row.get("map") != expected:
            raise DrawOsuUnsupported(
                "Held motion native reference differs from its exact translation proof"
            )
