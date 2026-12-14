"""Explicit, bounded static raster preparation for proven osu! subtree plans."""

from __future__ import annotations

import hashlib
import io
import math
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Self

import resvg_py
from PIL import Image

from beatwright.model import JsonObject
from beatwright.render.capture_cost import CaptureCost, check_sampled_capture
from beatwright.render.composition_svg import (
    MAX_SVG_CHARS,
    RASTER_BACKEND,
    EmbeddedImages,
    append_composition_frame_svg,
)
from beatwright.render.frames import admit_draw_frame_set
from beatwright.runtime.scene import ValidatedDrawScene, _rational, open_native
from beatwright.targets.osu.canvas import canvas_projection
from beatwright.targets.osu.commands import (
    MAX_DIRECT_COMMANDS,
    DrawOsuUnsupported,
    _command,
    _integer,
    _number,
    _opacity_command_count,
    _opacity_commands,
)
from beatwright.targets.osu.group_motion import HeldGroupMotion, check_reference_frame

if TYPE_CHECKING:
    from beatwright.targets.osu.scene_plan import OsuScenePlan, TargetOperation


MAX_BAKES = 64
MAX_BAKE_WORK = 32 * 1024 * 1024
MAX_ASSET_PIXELS = 16 * 1024 * 1024
MAX_ASSET_BYTES = 32 * 1024 * 1024
MAX_SURFACE_PIXELS = 16 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class PreparedOsuScene:
    """Ordered storyboard lines and materialized textures for one output."""

    lines: tuple[str, ...]
    assets: tuple[tuple[str, bytes], ...]
    command_count: int
    bakes: tuple[JsonObject, ...]
    scope_id: str | None = None
    source_scene_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PhysicalOutputEstimate:
    """Structural work for one operation or one shared physical capture."""

    owners: tuple[str, ...]
    source_path: tuple[str, ...]
    classification: str
    reason: str = ""
    capture_key: str | None = None
    runs: tuple[tuple[Fraction, Fraction], ...] = ()
    samples: int = 0
    raster_count: int = 0
    raster_work_pixels: int = 0
    raster_asset_pixels: int = 0
    peak_surface_pixels: int = 0
    commands: int = 0
    assets: tuple[tuple[str, bytes], ...] = ()
    output_index: int | None = None
    capture_cost: CaptureCost | None = None

    def to_dict(self: Self) -> JsonObject:
        """Serialize the owners, time ranges, and cost of one physical output."""
        return {
            "output_index": self.output_index,
            "owners": list(self.owners),
            "source_path": list(self.source_path),
            "classification": self.classification,
            "capture_key": self.capture_key,
            "runs": [{"start_ms": _rational(a), "end_ms": _rational(b)} for a, b in self.runs],
            "samples": self.samples,
            "raster_count": self.raster_count,
            "raster_work_pixels": self.raster_work_pixels,
            "raster_asset_pixels": self.raster_asset_pixels,
            "peak_surface_pixels": self.peak_surface_pixels,
            "commands": self.commands,
            "direct_asset_paths": [path for path, _ in self.assets],
            "capture_cost": self.capture_cost.to_dict() if self.capture_cost else None,
        }


def estimate_osu_operation(plan: OsuScenePlan, op: TargetOperation) -> PhysicalOutputEstimate:
    """Translate an independent source operation into its physical contribution."""
    commands = op.command_count
    if op.classification == "bounded_raster_bake":
        opacity = op.outer_opacity.track if op.outer_opacity else None
        if op.visibility_runs and opacity is not None:
            raise DrawOsuUnsupported("Visibility-state captures cannot factor outer opacity")
        commands = (
            sum(2 + _opacity_command_count(None, start) for start, _ in op.visibility_runs)
            if op.visibility_runs
            else 2 + _opacity_command_count(opacity, op.start_ms)
        )
    if isinstance(op.motion, HeldGroupMotion):
        commands += len(op.motion.poses) - 1
    return PhysicalOutputEstimate(
        owners=(plan.scene.id,),
        source_path=op.source_path,
        classification=op.classification,
        reason=op.reason,
        runs=op.visibility_runs,
        samples=int(op.classification == "bounded_raster_bake"),
        raster_count=int(op.classification == "bounded_raster_bake"),
        raster_work_pixels=op.raster_work_pixels,
        raster_asset_pixels=op.raster_width * op.raster_height,
        peak_surface_pixels=op.peak_surface_pixels,
        commands=commands,
        assets=op.assets,
        capture_cost=getattr(op, "capture_cost", None),
    )


def admit_physical_outputs(
    estimates: Iterable[PhysicalOutputEstimate], *, allow_static_bake: bool = False
) -> dict[str, int]:
    """Fold frozen contributions in physical order before sampling or allocation."""
    count = work = pixels = commands = 0
    direct_assets: dict[str, bytes] = {}
    asset_events: list[tuple[PhysicalOutputEstimate, bytes | None, int, int]] = []
    crossings: dict[str, PhysicalOutputEstimate] = {}
    last = None

    def crossed(name: str, required: int, limit: int, estimate: PhysicalOutputEstimate) -> None:
        if required > limit and name not in crossings:
            crossings[name] = estimate

    def detail(
        name: str, required: int, limit: int, estimate: PhysicalOutputEstimate | None
    ) -> str:
        if estimate is None:
            return f". {name} required {required}, limit {limit}, phase physical output admission"
        return (
            f". {name} required {required}, limit {limit}, phase physical output admission, "
            f"owners {estimate.owners!r}, source_path {estimate.source_path!r}, "
            f"output_index {estimate.output_index!r}, capture_key {estimate.capture_key!r}"
        )

    for estimate in estimates:
        last = estimate
        owner = estimate.owners[0] if estimate.owners else "scope"
        if estimate.classification == "unsupported":
            raise DrawOsuUnsupported(f"{owner}/{estimate.source_path!r}: {estimate.reason}")
        if estimate.classification == "direct":
            commands += estimate.commands
            crossed("commands", commands, MAX_DIRECT_COMMANDS, estimate)
            for path, data in estimate.assets:
                if path in direct_assets and direct_assets[path] != data:
                    raise DrawOsuUnsupported("Conflicting direct asset bytes share a path")
                if path not in direct_assets:
                    asset_events.append((estimate, data, 0, 0))
                direct_assets[path] = data
            continue
        if estimate.classification != "bounded_raster_bake":
            raise DrawOsuUnsupported(f"Unimplemented target treatment {estimate.classification}")
        if not allow_static_bake:
            raise DrawOsuUnsupported(
                f"{owner}/{estimate.source_path!r}: needs a bounded raster. Omit --direct-only"
            )
        asset_events.append((estimate, None, estimate.raster_count, estimate.raster_asset_pixels))
        count += estimate.raster_count
        pixels += estimate.raster_asset_pixels
        work += estimate.raster_work_pixels
        commands += estimate.commands
        crossed("rasters", count, MAX_BAKES, estimate)
        crossed("raster work pixels", work, MAX_BAKE_WORK, estimate)
        crossed("commands", commands, MAX_DIRECT_COMMANDS, estimate)
        if estimate.peak_surface_pixels > MAX_SURFACE_PIXELS:
            raise DrawOsuUnsupported(
                "Static bake exceeds 16 Mi-pixel surface estimate"
                + detail(
                    "surface pixels", estimate.peak_surface_pixels, MAX_SURFACE_PIXELS, estimate
                )
            )
    direct_pixels = direct_bytes = running_pixels = running_assets = 0
    for estimate, payload, rasters, raster_pixels in asset_events:
        running_assets += rasters
        running_pixels += raster_pixels
        if payload is not None:
            with Image.open(io.BytesIO(payload)) as image:
                area = image.width * image.height
            direct_pixels += area
            direct_bytes += len(payload)
            running_pixels += area
            running_assets += 1
            crossed("known asset bytes", direct_bytes, MAX_ASSET_BYTES, estimate)
        crossed("assets", running_assets, 256, estimate)
        crossed("asset pixels", running_pixels, MAX_ASSET_PIXELS, estimate)
    if direct_bytes > MAX_ASSET_BYTES or len(direct_assets) + count > 256:
        name, required, limit = (
            ("known asset bytes", direct_bytes, MAX_ASSET_BYTES)
            if direct_bytes > MAX_ASSET_BYTES
            else ("assets", len(direct_assets) + count, 256)
        )
        raise DrawOsuUnsupported(
            "osu! plan exceeds 32 MiB known asset bytes or 256 assets"
            + detail(name, required, limit, crossings.get(name, last))
        )
    pixels += direct_pixels
    if count > MAX_BAKES or work > MAX_BAKE_WORK or pixels > MAX_ASSET_PIXELS:
        name, required, limit = next(
            (name, required, limit)
            for name, required, limit in (
                ("rasters", count, MAX_BAKES),
                ("raster work pixels", work, MAX_BAKE_WORK),
                ("asset pixels", pixels, MAX_ASSET_PIXELS),
            )
            if required > limit
        )
        raise DrawOsuUnsupported(
            "Static bake set exceeds 64 rasters, 32 Mi-pixel work or 16 Mi-pixel asset bound"
            + detail(name, required, limit, crossings.get(name, last))
        )
    if commands > MAX_DIRECT_COMMANDS:
        raise DrawOsuUnsupported(
            "osu! scene set exceeds 4096 commands"
            + detail("commands", commands, MAX_DIRECT_COMMANDS, crossings.get("commands", last))
        )
    return {
        "static_bakes": count,
        "raster_work_pixels_upper_bound": work,
        "raster_asset_pixels_upper_bound": pixels,
        "commands_upper_bound": commands,
        "known_direct_asset_bytes": direct_bytes,
        "known_direct_asset_pixels": direct_pixels,
    }


def admit_osu_plans(
    plans: Sequence[OsuScenePlan], *, allow_static_bake: bool = False
) -> dict[str, int]:
    """Compatibility entry point for independent scene plans."""
    if not 1 <= len(plans) <= 4:
        raise DrawOsuUnsupported("osu! target planning requires one to four scenes")

    def estimates() -> Iterator[PhysicalOutputEstimate]:
        for plan in plans:
            if plan.scene_error:
                raise DrawOsuUnsupported(plan.scene_error)
            for op in plan.operations:
                yield estimate_osu_operation(plan, op)

    return admit_physical_outputs(estimates(), allow_static_bake=allow_static_bake)


def _subtree_frame(scene: ValidatedDrawScene, op: TargetOperation, frame: JsonObject) -> JsonObject:
    ids = tuple(row.id for row in scene.rects[op.first : op.end])
    selected = set(ids)
    active = frame["drawables"]
    rows = [row for row in active if row["id"] in selected]
    if tuple(row["id"] for row in rows) != ids:
        raise DrawOsuUnsupported("Static bake sample does not contain its complete ordered subtree")
    positions = {row["id"]: index for index, row in enumerate(rows)}
    passes = []
    for pass_ in frame.get("passes", ()):
        covered = [row["id"] for row in active[pass_["first"] : pass_["end"]]]
        overlap = selected.intersection(covered)
        if not overlap:
            continue
        if overlap != set(covered):
            raise DrawOsuUnsupported("Static bake would split an enclosing isolated pass")
        passes.append({**pass_, "first": positions[covered[0]], "end": positions[covered[-1]] + 1})
    retained = {pass_["id"] for pass_ in passes}
    if any(p.get("parent_id") is not None and p["parent_id"] not in retained for p in passes):
        raise DrawOsuUnsupported("Static bake would discard an enclosing pass")
    composition = scene.composition
    if composition is None:
        raise DrawOsuUnsupported("Static bake requires a composition profile")
    return {"composition_profile": composition.profile, "drawables": rows, "passes": passes}


def _render(
    scene: ValidatedDrawScene,
    op: TargetOperation,
    frame: JsonObject,
    directory: Path,
    projection: JsonObject,
) -> tuple[bytes, tuple[int, int, int, int]]:
    width, height = scene.canvas_width, scene.canvas_height
    ow, oh = op.raster_width, op.raster_height
    actual = admit_draw_frame_set(
        width, height, (frame,), output_width=ow, output_height=oh, fitted_viewport=True
    )
    check_sampled_capture(actual, op.capture_cost)
    chunks = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{ow}" height="{oh}" '
        f'viewBox="0 0 {ow} {oh}" overflow="hidden">',
        f'<svg x="{projection["offset_x"]}" y="{projection["offset_y"]}" '
        f'width="{width * projection["scale"]}" height="{height * projection["scale"]}" '
        f'viewBox="0 0 {width} {height}" overflow="hidden">',
        '<defs><clipPath id="composition-canvas-clip" clipPathUnits="userSpaceOnUse">'
        f'<rect x="0" y="0" width="{width}" height="{height}"/>'
        '</clipPath></defs><g clip-path="url(#composition-canvas-clip)">',
    ]
    images = EmbeddedImages(directory, chunks)
    append_composition_frame_svg(chunks, frame, width, height, images=images, frame_index=0)
    chunks.append("</g></svg></svg>")
    if sum(map(len, chunks)) > MAX_SVG_CHARS:
        raise DrawOsuUnsupported("Static bake SVG exceeds 64 MiB")
    png = resvg_py.svg_to_bytes(svg_string="".join(chunks), skip_system_fonts=True)
    if len(png) > MAX_ASSET_BYTES:
        raise DrawOsuUnsupported("Static bake PNG exceeds 32 MiB")
    with Image.open(io.BytesIO(png)) as source:
        if source.size != (ow, oh):
            raise DrawOsuUnsupported("Static bake raster dimensions differ from its plan")
        rgba = source.convert("RGBA")
    box = rgba.getchannel("A").getbbox()
    # Keep a transparent sprite for an explicitly requested empty operation.
    box = box or (0, 0, 1, 1)
    cropped = rgba.crop(box)
    encoded = io.BytesIO()
    cropped.save(encoded, format="PNG", optimize=False, compress_level=9)
    return encoded.getvalue(), box


def _appearance_frame(op: TargetOperation, frame: JsonObject) -> JsonObject:
    """Remove the proven outer factor without dividing by a sampled opacity."""
    outer = op.outer_opacity
    if outer is None:
        return frame
    field = "drawables" if outer.kind == "drawable" else "passes"
    if sum(row["id"] == outer.id for row in frame[field]) != 1:
        raise DrawOsuUnsupported("Outer opacity target is missing or duplicated in bake sample")
    return {
        **frame,
        field: [{**row, "opacity": 1.0} if row["id"] == outer.id else row for row in frame[field]],
    }


def prepare_osu_scene(
    plan: OsuScenePlan,
    project: JsonObject,
    *,
    directory: Path,
    sample: Callable[[Fraction], JsonObject] | None = None,
    budget: OsuAssetBudget | None = None,
) -> PreparedOsuScene:
    """Execute an admitted plan in memory, preserving its operation order.

    Caller must admit every scene together first. No output files or input assets
    are written here. The bake is a single spatial raster, never temporal fitting.
    """
    if dict(plan.projection) != canvas_projection(project):
        raise DrawOsuUnsupported("osu! plan projection differs from held project settings")
    scene = plan.scene
    if plan.scene_error or any(op.classification == "unsupported" for op in plan.operations):
        raise DrawOsuUnsupported("Cannot execute a plan with unsupported operations")
    budget = OsuAssetBudget() if budget is None else budget
    lines: list[str] = []
    assets: dict[str, bytes] = {}
    bakes: list[JsonObject] = []
    count = 0
    session = None
    sampler = sample
    try:
        if sampler is None and any(
            op.classification == "bounded_raster_bake" for op in plan.operations
        ):
            session = open_native(scene)
            sampler = session.sample
        for op in plan.operations:
            if op.classification == "direct":
                budget.admit(PreparedOsuScene(op.lines, op.assets, op.command_count, ()))
                lines.extend(op.lines)
                assets.update((path, budget.assets[path]) for path, _ in op.assets)
                count += op.command_count
                continue
            if op.classification != "bounded_raster_bake":
                raise DrawOsuUnsupported("Unsupported target treatment")
            if sampler is None:
                raise DrawOsuUnsupported("Static bake requires a scene sampler")
            frame = _subtree_frame(scene, op, sampler(op.start_ms))
            if isinstance(op.motion, HeldGroupMotion):
                check_reference_frame(op.motion, scene, frame)
            frame = _appearance_frame(op, frame)
            data, box = _render(scene, op, frame, directory, dict(plan.projection))
            digest = hashlib.sha256(data).hexdigest()
            path = f"sb/{digest}.png"
            assets[path] = data
            left, top, right, bottom = box
            scale = 480 / 540
            # The crop already lives on the reference stage's integer pixel
            # grid. Only the stage-to-storyboard coordinate conversion remains.
            px = 320 + ((left + right) / 2 - 480) * scale
            py = (top + bottom) / 2 * scale
            if not all(math.isfinite(v) for v in (px, py, scale)):
                raise DrawOsuUnsupported("Nonfinite baked sprite projection")
            start, end = _integer(op.start_ms, "Bake start"), _integer(op.end_ms, "Bake end")
            item = [
                f'Sprite,Foreground,Centre,"{path}",{_number(px)},{_number(py)}',
                _command("M", start, start, px, py),
                _command("V", start, start, scale, scale),
            ]
            if isinstance(op.motion, HeldGroupMotion):
                for pose in op.motion.poses[1:]:
                    at = start + pose.offset_ms
                    mx, my = px + pose.dx * scale, py + pose.dy * scale
                    item.append(_command("M", at, at, mx, my, mx, my))
            opacity = op.outer_opacity.track if op.outer_opacity is not None else None
            item.extend(_opacity_commands(opacity, start, end))
            budget.admit(PreparedOsuScene(tuple(item), ((path, data),), len(item) - 1, ()))
            assets[path] = budget.assets[path]
            lines.extend(item)
            count += len(item) - 1
            bakes.append(
                {
                    "source_path": list(op.source_path),
                    "first": op.first,
                    "end": op.end,
                    "asset": path,
                    "sha256": digest,
                    "encoded_bytes": len(data),
                    "crop": list(box),
                    "raster_resolution": [op.raster_width, op.raster_height],
                    "registration": "target_reference_stage_pixels_v2",
                    "backend": RASTER_BACKEND,
                    "alpha": "encoded_srgb_source_over_v1",
                    "temporal_sampling": None,
                    "pixel_error_measured": None,
                    "outer_opacity": op.outer_opacity.to_dict() if op.outer_opacity else None,
                    "motion": op.motion.to_dict() if op.motion else None,
                }
            )
    finally:
        if session is not None:
            session.close()
    return PreparedOsuScene(tuple(lines), tuple(assets.items()), count, tuple(bakes))


class OsuAssetBudget:
    """Incremental retained-output admission before another raster is prepared."""

    def __init__(self: Self) -> None:
        self.assets: dict[str, bytes] = {}
        self.commands = self.encoded_bytes = self.pixels = 0

    def admit(self: Self, output: PreparedOsuScene) -> dict[str, int]:
        """Charge a prepared output and deduplicate textures by path."""
        pending: dict[str, bytes] = {}
        commands = self.commands + output.command_count
        for path, data in output.assets:
            existing = self.assets.get(path, pending.get(path))
            if existing is not None and existing != data:
                raise DrawOsuUnsupported("Conflicting bytes share an osu! asset path")
            if existing is None:
                pending[path] = data
        encoded_bytes = self.encoded_bytes + sum(map(len, pending.values()))
        pixels = self.pixels
        for data in pending.values():
            with Image.open(io.BytesIO(data)) as png:
                pixels += png.width * png.height
        if commands > MAX_DIRECT_COMMANDS or len(self.assets) + len(pending) > 256:
            raise DrawOsuUnsupported("osu! delivery exceeds command or asset count bound")
        if encoded_bytes > MAX_ASSET_BYTES or pixels > MAX_ASSET_PIXELS:
            raise DrawOsuUnsupported("osu! delivery exceeds 32 MiB encoded or 16 Mi-pixels decoded")
        self.assets.update(pending)
        self.commands, self.encoded_bytes, self.pixels = commands, encoded_bytes, pixels
        return self.report()

    def report(self: Self) -> dict[str, int]:
        """Report the commands and texture resources admitted so far."""
        return {
            "asset_count": len(self.assets),
            "asset_bytes": self.encoded_bytes,
            "asset_pixels": self.pixels,
            "command_count": self.commands,
        }


def admit_prepared_osu(outputs: Iterable[PreparedOsuScene]) -> dict[str, int]:
    """Bound all final encoded assets and commands before delivery staging."""
    budget = OsuAssetBudget()
    for output in outputs:
        budget.admit(output)
    return budget.report()
