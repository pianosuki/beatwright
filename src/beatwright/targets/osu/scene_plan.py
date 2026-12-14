"""Read-only osu! target planning for admitted shared-engine draw scenes."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from typing import Self, cast

from beatwright.model import JsonObject
from beatwright.model.composition import MAX_PASS_WORK_PIXELS, MAX_SURFACE_PIXELS, IsolationPass
from beatwright.render.capture_cost import CaptureCost, estimate_capture
from beatwright.runtime.scene import (
    AffineDrawable,
    Rect,
    ValidatedDrawScene,
    drawable_assets,
    drawable_bindings,
)
from beatwright.targets.osu.affine import plan_affine_osu
from beatwright.targets.osu.canvas import canvas_projection
from beatwright.targets.osu.commands import (
    DrawOsuUnsupported,
    ScalarTrack,
    _integer,
    _plan_rect_osu,
)
from beatwright.targets.osu.group_motion import HeldGroupMotion, prove_group_motion
from beatwright.targets.osu.motion import DirectLeafMotion, MotionProof, emit_direct_leaf
from beatwright.targets.osu.opacity import OpacityProof

MAX_STATIC_BAKE_PIXELS = 4 * 1024 * 1024
CLASSIFICATIONS = (
    "direct",
    "bounded_fit",
    "bounded_raster_bake",
    "explicit_author_variant",
    "unsupported",
)

# Only operators that depend solely on their operands can prove constancy.
# A single sample cannot establish constancy for time-dependent or unknown operators.
_STATIC_OPERATORS = {
    "constant_v1": (),
    "affine_components_v1": ("position", "pivot", "angle", "shear", "scale"),
    "affine_coefficients_v1": ("a", "b", "c", "d", "tx", "ty"),
    "affine_compose_v1": ("parent", "child"),
    "scalar_math_v1": ("left", "right"),
    "color_multiply_v1": ("left", "right"),
    "pack_vec2_v1": ("x", "y"),
    "radians_v1": ("value",),
    "spatial_v1": ("value",),
}


def _exact(time: Fraction) -> dict[str, str]:
    return {"numerator": str(time.numerator), "denominator": str(time.denominator)}


def _source_path(row: Rect | AffineDrawable) -> tuple[str, ...]:
    return getattr(row, "source_path", (row.id,))


@dataclass(frozen=True, slots=True)
class OuterOpacity:
    """A separately emitted fade proved for a drawable or isolation pass."""

    kind: str
    id: str
    root_id: str
    track: ScalarTrack

    def to_dict(self: Self) -> JsonObject:
        """Serialize an opacity track relative to the operation start."""
        return {
            "kind": self.kind,
            "id": self.id,
            "root_id": self.root_id,
            "time_basis": "milliseconds_relative_to_operation_start",
            "default": self.track.default,
            "segments": [
                {"start_ms": a, "end_ms": b, "from": first, "to": last}
                for a, b, first, last in self.track.segments
            ],
        }


@dataclass(frozen=True, slots=True)
class TargetOperation:
    """The delivery treatment and resource costs for a contiguous range of rows."""

    first: int
    end: int
    source_path: tuple[str, ...]
    start_ms: Fraction
    end_ms: Fraction
    classification: str
    reason: str
    lines: tuple[str, ...] = ()
    assets: tuple[tuple[str, bytes], ...] = ()
    command_count: int = 0
    peak_surface_pixels: int = 0
    pass_work_pixels: int = 0
    raster_work_pixels: int = 0
    raster_width: int = 0
    raster_height: int = 0
    outer_opacity: OuterOpacity | None = None
    visibility_runs: tuple[tuple[Fraction, Fraction], ...] = ()
    capture_cost: CaptureCost | None = None
    motion: DirectLeafMotion | HeldGroupMotion | None = None
    source_inspection_pixels: int = 0

    def to_dict(self: Self, scene: ValidatedDrawScene) -> JsonObject:
        """Report the treatment, source rows, and proof or refusal details."""
        members = []
        for index in range(self.first, self.end):
            row = scene.rects[index]
            start, end = cast(
                "tuple[Fraction, Fraction]",
                row.exact_window
                if row.exact_window is not None
                else (scene.start_ms, scene.end_ms),
            )
            members.append(
                {
                    "index": index,
                    "id": row.id,
                    "kind": getattr(row, "kind", "rect"),
                    "source_path": list(_source_path(row)),
                    "path_basis": "captured" if hasattr(row, "source_path") else "drawable_id",
                    "start_ms": _exact(start),
                    "end_ms": _exact(end),
                    "width": row.width,
                    "height": row.height,
                    "fill": row.fill,
                    "bindings": [
                        {"id": ref.id, "type": kind} for ref, kind in drawable_bindings(row)
                    ],
                    "captured_assets": [a.capture_sha256 for a in drawable_assets(row)],
                    "geometry_sha256": row.text_run.geometry_sha256
                    if isinstance(row, AffineDrawable) and row.text_run is not None
                    else None,
                }
            )
        bake = self.classification == "bounded_raster_bake"
        return {
            "first": self.first,
            "end": self.end,
            "source_path": list(self.source_path),
            "start_ms": _exact(self.start_ms),
            "end_ms": _exact(self.end_ms),
            "classification": self.classification,
            "reason": self.reason,
            "alternatives": ["compiled_timeline", "supply_portable_author_variant", "video"]
            if self.classification == "unsupported"
            else [],
            "members": members,
            "direct_commands": self.command_count,
            "source_inspection_pixels": self.source_inspection_pixels,
            "direct_assets": [
                {"path": path, "encoded_bytes": len(data)} for path, data in self.assets
            ],
            "raster_preparation": {
                "frames": 1,
                "frame_rate": None,
                "resolution": [self.raster_width, self.raster_height],
                "sampling_policy": "target_reference_stage_pixels_v2",
                "pixels_per_logical_unit": [
                    _exact(
                        min(Fraction(960, scene.canvas_width), Fraction(540, scene.canvas_height))
                    )
                ]
                * 2,
                "viewport": "projected_canvas_clipped_on_transparent_reference_stage",
                "profile": (scene.composition.profile if scene.composition is not None else None),
                "transparent_background": True,
                "max_sprites": 1,
                "logical_peak_surface_pixels_estimate": self.peak_surface_pixels,
                "logical_pass_work_pixels_estimate": self.pass_work_pixels,
                "logical_total_work_pixels_estimate": self.raster_work_pixels,
                "capture_cost": self.capture_cost.to_dict() if self.capture_cost else None,
                "encoded_bytes": None,
                "pixel_error_measured": None,
            }
            if bake
            else None,
            "outer_opacity": self.outer_opacity.to_dict() if self.outer_opacity else None,
            "motion": self.motion.to_dict() if self.motion else None,
            "proof": {
                "direct": "direct_command_graph",
                "bounded_raster_bake": "held_translation_with_constant_residual_appearance"
                if isinstance(self.motion, HeldGroupMotion)
                else "static_appearance_with_direct_outer_opacity"
                if self.outer_opacity
                else "structural_time_invariance",
                "unsupported": None,
            }[self.classification],
        }


@dataclass(frozen=True, slots=True)
class OsuScenePlan:
    """The ordered delivery operations for one verified source scene."""

    scene: ValidatedDrawScene
    projection: tuple[tuple[str, object], ...]
    operations: tuple[TargetOperation, ...]
    scene_error: str | None = None

    @property
    def lines(self: Self) -> tuple[str, ...]:
        """Return the direct storyboard lines in output order."""
        return tuple(line for op in self.operations for line in op.lines)

    @property
    def assets(self: Self) -> tuple[tuple[str, bytes], ...]:
        """Return the prepared textures deduplicated by path."""
        return tuple(dict(asset for op in self.operations for asset in op.assets).items())

    def to_dict(self: Self) -> JsonObject:
        """Report the plan's source identity, treatments, and estimated costs."""
        return {
            "format": "beatwright.osu_scene_plan",
            "version": 1,
            "target": "osu",
            "scene_id": self.scene.id,
            "scene_version": self.scene.version,
            "snapshot_digest": self.scene.digest,
            "snapshot_wire_sha256": hashlib.sha256(self.scene.raw.encode()).hexdigest(),
            "prepared_plan_sha256": self.scene.plan_sha256,
            "author_sha256": self.scene.author_sha256,
            "projection": dict(self.projection),
            "scene_error": self.scene_error,
            "window_policy": "start_inclusive_end_exclusive",
            "classifications": list(CLASSIFICATIONS),
            "tolerances": {
                "time_quantization_ms": 0,
                "allow_temporal_fit": False,
                "certified_pixel_error": None,
                "measured_pixel_error": None,
            },
            "passes": [p.to_dict() for p in self.scene.composition.passes]
            if self.scene.composition
            else [],
            "operations": [op.to_dict(self.scene) for op in self.operations],
        }


def _static_slots(slots: Sequence[JsonObject]) -> dict[str, bool]:
    """Propagate constancy through the prepared plan's topological slot order."""
    static: list[bool] = []
    by_id: dict[str, bool] = {}
    for index, node in enumerate(slots):
        args = node.get("operands") if isinstance(node, dict) else None
        if (
            type(args) is not list
            or any(type(arg) is not dict for arg in args)
            or type(node.get("slot")) is not int
            or node["slot"] != index
            or type(node.get("op")) is not str
            or type(node.get("id")) is not str
            or node["id"] in by_id
        ):
            raise DrawOsuUnsupported("Malformed instruction in static dependency proof")
        op = node.get("op")
        expected = _STATIC_OPERATORS.get(op) if isinstance(op, str) else None
        fixed = expected == tuple(arg.get("address") for arg in args) and all(
            type(slot := arg.get("slot")) is int and 0 <= slot < index and static[slot]
            for arg in args
        )
        static.append(fixed)
        by_id[node["id"]] = fixed
    return by_id


def _static_operation(
    scene: ValidatedDrawScene,
    first: int,
    end: int,
    path: tuple[str, ...],
    static: Mapping[str, bool],
    opacity_proof: OpacityProof | None,
    group: IsolationPass | None,
    resolution: tuple[int, int],
    scene_error: str | None,
    instruction_count: int,
    motion: HeldGroupMotion | None = None,
) -> TargetOperation:
    rows = scene.rects[first:end]
    composition = scene.composition
    if composition is None:
        raise DrawOsuUnsupported("Static bake requires a composition profile")
    passes = [p for p in composition.passes if first <= p.first and p.end <= end]
    windows = [cast("tuple[Fraction, Fraction]", row.exact_window) for row in rows]
    start = min(w[0] for w in windows)
    finish = max(w[1] for w in windows)
    args = first, end, path, start, finish
    try:
        if scene_error:
            raise DrawOsuUnsupported(scene_error)
        for time in (start, finish):
            _integer(time, "Static bake anchor")
        if any(window != (start, finish) for window in windows):
            raise DrawOsuUnsupported("Subtree members have different visibility windows")
        # Only the completed unit may carry target opacity. A shared root
        # inside a leaf or nested pass is a separate application of that alpha.
        outer = group if group else rows[0]
        opacity = None
        for row in rows:
            for ref, kind in drawable_bindings(row):
                if outer is row and ref is row.opacity_ref and kind == "scalar":
                    continue
                if kind == "map" and motion is not None:
                    continue
                if not static.get(ref.id):
                    raise DrawOsuUnsupported(
                        f"Drawable {_source_path(row)!r} has no static proof for {kind} {ref.id!r}"
                    )
        for p in passes:
            if p is not outer and not static.get(p.opacity_ref.id):
                raise DrawOsuUnsupported(f"Isolated group {p.source_path!r} opacity is not static")
        if not static.get(outer.opacity_ref.id):
            if opacity_proof is None:
                raise DrawOsuUnsupported("Animated outer opacity requires an opacity proof")
            track = opacity_proof.track(outer.opacity_ref.id, int(start), int(finish))
            opacity = OuterOpacity(
                "pass" if group else "drawable", outer.id, outer.opacity_ref.id, track
            )
        width, height = resolution
        area = width * height
        if (
            area > MAX_STATIC_BAKE_PIXELS
            or scene.canvas_width * scene.canvas_height > MAX_STATIC_BAKE_PIXELS
        ):
            raise DrawOsuUnsupported("Static raster exceeds the 4 Mi-pixel raster limit")
        cost = estimate_capture(
            (scene,),
            tuple((0, i) for i in range(first, end)),
            start,
            width=width,
            height=height,
            instruction_counts=(instruction_count,),
            fitted_viewport=True,
            reference_centers=motion.reference_centers if motion is not None else None,
        )
        peak, work = cost.peak_surface_pixels, cost.raster_work_pixels
        if peak > MAX_SURFACE_PIXELS or work > MAX_PASS_WORK_PIXELS:
            resource, required, limit = (
                ("surface pixels", peak, MAX_SURFACE_PIXELS)
                if peak > MAX_SURFACE_PIXELS
                else ("raster work pixels", work, MAX_PASS_WORK_PIXELS)
            )
            raise DrawOsuUnsupported(
                "Static raster exceeds 16 Mi-pixel peak or 32 Mi-pixel work. "
                f"{resource} required {required}, limit {limit}, phase capture admission, "
                f"scene {scene.id!r}, source_path {path!r}"
            )
    except ValueError as error:
        return TargetOperation(*args, "unsupported", str(error))
    return TargetOperation(
        *args,
        "bounded_raster_bake",
        "One registered isolated rectangle capture with exact held stage-pixel translations"
        if motion is not None
        else "Static ordered appearance with a directly representable outer opacity track"
        if opacity
        else "One constant ordered display list with a common exact window. Rasterize on transparency",
        outer_opacity=opacity,
        peak_surface_pixels=peak,
        pass_work_pixels=cost.pass_work_pixels,
        raster_work_pixels=work,
        raster_width=width,
        raster_height=height,
        capture_cost=cost,
        motion=motion,
    )


def _composition_operations(
    scene: ValidatedDrawScene,
    projection: JsonObject,
    scene_error: str | None,
    *,
    directory: Path | None = None,
    motion_proofs: Mapping[int, DirectLeafMotion | HeldGroupMotion] | None = None,
    image_facts: dict[tuple[str, int, int], bool] | None = None,
) -> Iterator[TargetOperation]:
    # Rasterize on the delivery pixel grid, including the fit offset and canvas
    # clip. A separately rounded canvas grid would require a second resampling.
    resolution = projection["reference_width"], projection["reference_height"]
    plan = json.loads(scene.plan)
    try:
        static = _static_slots(plan["instructions"])
        opacity_proof = OpacityProof(plan)
        motion_proof = MotionProof(plan)
    except DrawOsuUnsupported as error:
        static = {}
        opacity_proof = None
        scene_error = str(error)
    image_facts = {} if image_facts is None else image_facts
    composition = scene.composition
    if composition is None:
        raise DrawOsuUnsupported("Composition operations require a composition profile")
    top = {p.first: p for p in composition.passes if p.parent_id is None}
    first = 0
    while first < len(scene.rects):
        group = top.get(first)
        end = group.end if group else first + 1
        lead = scene.rects[first]
        path = group.source_path if group else _source_path(lead)
        motion = (motion_proofs or {}).get(first)
        motion_error = None
        if (
            not scene_error
            and motion is None
            and any(
                isinstance(window_row, AffineDrawable) and not static.get(window_row.map_ref.id)
                for window_row in scene.rects[first:end]
            )
        ):
            try:
                motion = (
                    prove_group_motion(scene, group, motion_proof, static, projection)
                    if group
                    else motion_proof.prove(cast("AffineDrawable", lead))
                )
            except DrawOsuUnsupported as error:
                motion_error = str(error)
        if isinstance(motion, DirectLeafMotion) and group is None:
            row = cast("AffineDrawable", lead)
            window = cast("tuple[Fraction, Fraction]", row.exact_window)
            try:
                lines, assets, commands, metadata = emit_direct_leaf(
                    scene, row, projection, directory, proof=motion, asset_facts=image_facts
                )
                yield TargetOperation(
                    first,
                    end,
                    path,
                    *window,
                    "direct",
                    "Elementary animated leaf with guarded swept support and direct target commands",
                    tuple(lines),
                    tuple(assets.items()),
                    commands,
                    motion=replace(motion, image_appearance=metadata["image_appearance"])
                    if row.kind == "image"
                    else motion,
                    source_inspection_pixels=metadata.get("image_alpha_inspection_pixels", 0),
                )
            except (ValueError, OSError) as error:
                yield TargetOperation(
                    first,
                    end,
                    path,
                    *window,
                    "unsupported",
                    str(error),
                    motion=motion,
                    source_inspection_pixels=getattr(error, "source_inspection_pixels", 0),
                )
            first = end
            continue
        if isinstance(motion, HeldGroupMotion):
            try:
                # Every alpha factor, including isolated root alpha, is bounded.
                for p in composition.passes:
                    if first <= p.first and p.end <= end:
                        motion_proof.opacity(
                            motion_proof.nodes[p.opacity_ref.id], motion.start, motion.end
                        )
                for window_row in scene.rects[first:end]:
                    motion_proof.opacity(
                        motion_proof.nodes[window_row.opacity_ref.id], motion.start, motion.end
                    )
            except DrawOsuUnsupported as error:
                yield TargetOperation(
                    first,
                    end,
                    path,
                    *cast("tuple[Fraction, Fraction]", lead.exact_window),
                    "unsupported",
                    str(error),
                )
                first = end
                continue
        operation = _static_operation(
            scene,
            first,
            end,
            path,
            static,
            opacity_proof,
            group,
            resolution,
            scene_error,
            len(plan["instructions"]),
            motion=motion if isinstance(motion, HeldGroupMotion) else None,
        )
        if motion_error and operation.classification == "unsupported":
            operation = replace(
                operation, reason=f"{operation.reason}. Motion alternative failed ({motion_error})"
            )
        yield operation
        first = end


def _sprite_commands(lines: Iterable[str]) -> Iterator[list[str]]:
    chunks: list[list[str]] = []
    for line in lines:
        if line.startswith("Sprite,"):
            chunks.append([])
        chunks[-1].append(line)
    return iter(chunks)


def plan_osu_scene(
    scene: ValidatedDrawScene,
    project: JsonObject,
    *,
    directory: Path | None = None,
    motion_proofs: Mapping[int, DirectLeafMotion | HeldGroupMotion] | None = None,
    image_facts: dict[tuple[str, int, int], bool] | None = None,
) -> OsuScenePlan:
    """Inspect a validated scene and prepare direct commands entirely in memory."""
    if type(scene) is not ValidatedDrawScene:
        raise TypeError("Target planning requires a validated draw scene")
    projection = canvas_projection(project)
    settings = tuple(projection.items())
    scene_error = None
    if (projection["source_width"], projection["source_height"]) != (
        scene.canvas_width,
        scene.canvas_height,
    ):
        scene_error = "Scene canvas differs from project canvas"
    if scene.composition is not None:
        return OsuScenePlan(
            scene,
            settings,
            tuple(
                _composition_operations(
                    scene,
                    projection,
                    scene_error,
                    directory=directory,
                    motion_proofs=motion_proofs,
                    image_facts=image_facts,
                )
            ),
            scene_error,
        )
    refusals: dict[str, str] = {}
    lines: list[str] = []
    assets: dict[str, bytes] = {}
    try:
        if scene_error:
            raise DrawOsuUnsupported(scene_error)
        if scene.version == 3:
            lines, assets, _ = plan_affine_osu(
                scene, project, directory=directory, refusals=refusals
            )
        else:
            lines, assets, _ = _plan_rect_osu(scene, project, refusals=refusals)
    except (ValueError, OSError) as error:
        scene_error = str(error)
    commands = _sprite_commands(lines)
    ops = []
    for i, row in enumerate(scene.rects):
        window = cast(
            "tuple[Fraction, Fraction]",
            row.exact_window if row.exact_window is not None else (scene.start_ms, scene.end_ms),
        )
        args = i, i + 1, _source_path(row), *window
        failure = refusals.get(row.id, scene_error)
        if failure:
            ops.append(TargetOperation(*args, "unsupported", failure))
        else:
            item = tuple(next(commands))
            path = item[0].split('"')[1]
            ops.append(
                TargetOperation(
                    *args,
                    "direct",
                    "Representable tracks, integer anchors and geometry proved by the direct adapter",
                    item,
                    ((path, assets[path]),),
                    len(item) - 1,
                )
            )
    return OsuScenePlan(scene, settings, tuple(ops), scene_error)
