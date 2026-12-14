"""Check pixel-buffer budgets for the closed SVG dialect on the pinned renderer.

Clips bound final ink after resvg allocates intermediate layers. The estimates track live bytes
and cumulative allocation bytes separately. Both exclude process RSS, allocator overhead, parser
memory and CPU time.
"""

from __future__ import annotations

import importlib.metadata
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Self

import resvg_py

from beatwright.model import JsonObject
from beatwright.model.composition import ENCODED_PROFILE
from beatwright.model.text_runs import TextRun
from beatwright.render.svg_bounds import (
    BBox,
    RowBounds,
    _GraphCache,
    default_group_bounds,
    sampled_row_bounds,
    structural_row_bounds,
)

if TYPE_CHECKING:
    from beatwright.render.scene import ValidatedDrawScene

type _LayerAccounting = tuple[BBox | None, int, int]

POLICY = "resvg_0481_pixel_buffers_v1"
MAX_LAYERS = 131072
MAX_GEOMETRY_GLYPHS = 65536


@dataclass(frozen=True, slots=True)
class LayerCost:
    """Scratch space and allocation work attributed to one SVG layer."""

    owner: str
    operator: str
    width: int
    height: int
    source_bytes: int
    scratch_live_bytes: int
    allocation_bytes: int
    unknown_bounds: bool


@dataclass(frozen=True, slots=True)
class SvgCost:
    """Estimated live buffers and allocation work for an SVG capture."""

    peak_live_bytes: int
    allocation_bytes: int
    max_buffer_bytes: int
    decode_bytes: int
    scanline_live_bytes: int
    scanline_allocation_bytes: int
    layers: tuple[LayerCost, ...]

    @property
    def peak_pixels(self: Self) -> int:
        """Express peak live bytes as four-byte pixels, rounded up."""
        return (self.peak_live_bytes + 3) // 4

    @property
    def work_pixels(self: Self) -> int:
        """Express cumulative allocation bytes as four-byte pixels, rounded up."""
        return (self.allocation_bytes + 3) // 4

    def to_dict(self: Self) -> JsonObject:
        """Serialize the estimate with its accounting policy."""
        return {"policy": POLICY, **asdict(self)}


def admit_cost(cost: SvgCost) -> None:
    """Use the same current physical limits in planning and execution."""
    from beatwright.model.composition import MAX_PASS_WORK_PIXELS, MAX_SURFACE_PIXELS

    if cost.peak_pixels > MAX_SURFACE_PIXELS or cost.work_pixels > MAX_PASS_WORK_PIXELS:
        raise ValueError(
            "Composition exceeds 16 Mi-pixel live surfaces or 32 Mi-pixel allocation work. "
            f"The required peak is {cost.peak_pixels}, work {cost.work_pixels}, "
            f"largest buffer {cost.max_buffer_bytes} bytes, policy {POLICY}"
        )


def _union(boxes: Sequence[BBox | None]) -> BBox | None:
    if not boxes:
        # usvg retains a nonempty default box for possibly empty groups.
        return (0.0, 0.0, 1.0, 1.0)
    present = [box for box in boxes if box is not None]
    if len(present) != len(boxes):
        return None
    return (
        min(b[0] for b in present),
        min(b[1] for b in present),
        max(b[2] for b in present),
        max(b[3] for b in present),
    )


def _extent(
    box: BBox | None, width: int, height: int, *, filtered: bool = False
) -> tuple[int, int]:
    """Clamp dimensions because ancestors can shift the child's coordinate system."""
    if box is None or not all(math.isfinite(v) for v in box):
        return 5 * width, 5 * height
    halo = 0 if filtered else 4
    return (
        min(5 * width, max(1, math.ceil(max(0, box[2] - box[0]))) + halo),
        min(5 * height, max(1, math.ceil(max(0, box[3] - box[1]))) + halo),
    )


class _Model:
    def __init__(
        self: Self,
        width: int,
        height: int,
        *,
        canvas_width: int,
        canvas_height: int,
        crop_flat_layers: bool = False,
    ) -> None:
        self.width, self.height = width, height
        self.crop_flat_layers = crop_flat_layers
        self.layers: list[LayerCost] = []
        self.max_decode_buffer = 0
        self.empty_box = default_group_bounds(
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            output_width=width,
            output_height=height,
        )

    def union(self: Self, boxes: Iterable[BBox | None]) -> BBox | None:
        # Child paths can disappear during SVG conversion (zero paint, empty
        # clip, invalid transform). The retained group then substitutes a unit
        # box. Include that alternative in its parent's union as well.
        return _union([*boxes, self.empty_box])

    def layer(
        self: Self,
        owner: str,
        operator: str,
        box: BBox | None,
        children: Sequence[_LayerAccounting] = (),
    ) -> _LayerAccounting:
        if self.crop_flat_layers and operator != "image":
            # The worker clips isolated image layers to the viewport.
            # Add the rasterization halo except for flat per-pixel tint layers.
            filtered = operator == "image_effects"
            w, h = _extent(box, self.width, self.height, filtered=filtered)
            if box is None:
                w, h = min(w, self.width), min(h, self.height)
            else:
                margin = 3 if filtered else 5
                left, top, right, bottom = box
                rw = min(self.width, math.ceil(right) + margin) - max(0, math.floor(left) - margin)
                rh = min(self.height, math.ceil(bottom) + margin) - max(0, math.floor(top) - margin)
                w, h = min(w, max(1, rw)), min(h, max(1, rh))
        else:
            w, h = _extent(box, self.width, self.height)
        area = w * h
        source = 0 if operator == "image" else 4 * area
        # All source operations generated here have at most these surfaces.
        # A mask's region-alpha and final-alpha buffers have disjoint lifetimes.
        scratch, allocated = {
            "clip": (5 * area, 9 * area),
            "mask": (5 * area, 10 * area),
            "image_effects": (4 * area, 8 * area),
            "opacity": (0, 4 * area),
            "image": (0, 0),
        }[operator]
        if len(self.layers) >= MAX_LAYERS:
            raise ValueError("SVG resource proof exceeds its layer bound")
        self.layers.append(
            LayerCost(owner, operator, w, h, source, scratch, allocated, box is None)
        )
        child_peak = max((c[1] for c in children), default=0)
        return box, source + max(scratch, child_peak), allocated + sum(c[2] for c in children)

    def rows(
        self: Self,
        frame: JsonObject,
        bounds: Sequence[RowBounds],
        *,
        owner: str,
        sampled_flat_images: bool = False,
        direct_images: bool = False,
    ) -> tuple[list[_LayerAccounting], int]:
        rows = frame["drawables"]
        nodes = []
        decode = 0
        for index, (row, geometry) in enumerate(zip(rows, bounds, strict=True)):
            name = f"{owner}/row/{index}"
            box = geometry.overall
            kind = row.get("kind", "rect")
            if kind == "text":
                run = TextRun.from_dict(row["text_run"])
                if len(geometry.glyphs) != len(run.contributions):
                    raise ValueError("SVG glyph resource bounds do not match the run")
                glyphs = []
                for i, (glyph, glyph_box) in enumerate(
                    zip(run.contributions, geometry.glyphs, strict=True)
                ):
                    asset = run.masks[glyph.mask_index]
                    decode += 4 * asset.pixel_width * asset.pixel_height
                    self.max_decode_buffer = max(
                        self.max_decode_buffer, 4 * asset.pixel_width * asset.pixel_height
                    )
                    glyphs.append(self.layer(f"{name}/glyph/{i}", "mask", glyph_box))
                nodes.append(self.layer(name, "opacity", box, glyphs))
            elif kind == "image":
                asset = row.get("asset")
                if asset is not None:
                    pw, ph = asset["pixel_width"], asset["pixel_height"]
                    if any(type(v) is not int or not 1 <= v <= 16384 for v in (pw, ph)):
                        raise ValueError("SVG image resource dimensions are invalid")
                    decode += 4 * pw * ph
                    self.max_decode_buffer = max(self.max_decode_buffer, 4 * pw * ph)
                # Cover both a tint (source + SourceGraphic clone) and plain
                # opacity (with the unfiltered antialias halo). Color sampling
                # is unnecessary for this conservative shared structural policy.
                color = row.get("color", {})
                untinted = sampled_flat_images and tuple(color.get(key) for key in "rgb") == (
                    1,
                    1,
                    1,
                )
                operator = "opacity" if untinted else "image_effects"
                if direct_images and untinted and row.get("opacity") == color.get("a") == 1:
                    # A filter-free use with unit opacity renders directly into
                    # its parent. Keep the image fill and source decode charges.
                    operator = "image"
                nodes.append(self.layer(name, operator, box))
            elif kind == "rect":
                nodes.append(self.layer(name, "opacity", box))
            else:
                raise ValueError(f"Unsupported SVG resource drawable kind {kind!r}")
        if "composition_profile" not in frame:
            if frame.get("passes"):
                raise ValueError("Legacy SVG frames cannot declare composition passes")
            return nodes, decode
        if frame["composition_profile"] != ENCODED_PROFILE:
            raise ValueError("Unsupported native composition profile")
        passes = frame.get("passes", [])
        if type(passes) is not list or len(passes) > 16:
            raise ValueError("SVG composition requires at most 16 passes")
        children: dict[str | None, list[JsonObject]] = {None: []}
        seen: set[str] = set()
        for p in passes:
            identity = p["id"]
            if type(identity) is not str or not identity or identity in seen:
                raise ValueError("Composition passes require unique IDs")
            first, end = p["first"], p["end"]
            if type(first) is not int or type(end) is not int or not 0 <= first < end <= len(rows):
                raise ValueError("Composition pass requires a valid drawable range")
            if p.get("parent_id") not in children:
                raise ValueError("Composition passes require canonical parent preorder")
            children[p.get("parent_id")].append(p)
            children[identity] = []
            seen.add(identity)
        order = []

        def scope(parent: str | None, first: int, end: int, depth: int) -> list[_LayerAccounting]:
            if depth > 8:
                raise ValueError("Composition nesting exceeds 8 passes")
            result, cursor = [], first
            for p in children[parent]:
                if not cursor <= p["first"] < p["end"] <= end:
                    raise ValueError("Composition passes must be nested and noninterleaving")
                result.extend(nodes[cursor : p["first"]])
                order.append(p["id"])
                nested = scope(p["id"], p["first"], p["end"], depth + 1)
                result.append(
                    self.layer(
                        f"{owner}/pass/{p['id']}",
                        "clip",
                        self.union([c[0] for c in nested]),
                        nested,
                    )
                )
                cursor = p["end"]
            result.extend(nodes[cursor:end])
            return result

        result = scope(None, 0, len(rows), 0)
        if order != [p["id"] for p in passes]:
            raise ValueError("Composition passes require canonical nested preorder")
        return result, decode


def _cost(
    width: int,
    height: int,
    frames: Sequence[JsonObject],
    geometry: Sequence[Sequence[RowBounds]],
    *,
    canvas_width: int,
    canvas_height: int,
    fitted_viewport: bool,
    max_drawables: int = 64,
    sampled_flat_images: bool = False,
    viewport_clips_flat_images: bool = False,
    crop_flat_layers: bool = False,
) -> SvgCost:
    if importlib.metadata.version("resvg-py") != "0.5.0" or resvg_py.__resvg_version__ != "0.48.1":
        raise ValueError(
            "SVG resource policy requires resvg-py 0.5.0. Install the locked dependencies"
        )
    if any(
        type(v) is not int or not 1 <= v <= 16384
        for v in (width, height, canvas_width, canvas_height)
    ):
        raise ValueError("Composition output dimensions are invalid")
    if not 0 <= len(frames) <= 4:
        raise ValueError("SVG rendering requires at most four scene frames")
    model = _Model(
        width,
        height,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
        crop_flat_layers=crop_flat_layers,
    )
    nodes, decode = [], 0
    for index, (frame, bounds) in enumerate(zip(frames, geometry, strict=True)):
        if len(frame["drawables"]) > max_drawables:
            raise ValueError(f"SVG scene exceeds {max_drawables} drawables")
        branch, pixels = model.rows(
            frame,
            bounds,
            owner=f"scene/{index}",
            sampled_flat_images=sampled_flat_images,
            direct_images=viewport_clips_flat_images,
        )
        nodes.extend(branch)
        decode += pixels
    if not viewport_clips_flat_images and any("composition_profile" in frame for frame in frames):
        nodes = [model.layer("canvas", "clip", model.union([c[0] for c in nodes]), nodes)]
    if fitted_viewport:
        nodes = [model.layer("fitted_viewport", "clip", model.union([c[0] for c in nodes]), nodes)]
    stage = width * height * 4
    # tiny-skia's AA coverage uses u16 runs + u8 alpha per scanline. Paths render serially in
    # 8191-square tiles, including four possible filter clear rectangles. The estimate counts
    # allocation volume and excludes CPU pixel visits.
    tile = 8191
    x, y = 5 * width, 5 * height
    columns, rows = (x + tile - 1) // tile, (y + tile - 1) // tile
    scanline_live = 3 * (min(x, tile) + 1)
    fills = 1 + sum(
        5 if layer.operator == "image_effects" else 3 if layer.operator == "mask" else 1
        for layer in model.layers
    )
    scanline_allocation = fills * 3 * rows * (x + columns)
    if crop_flat_layers:
        # Coverage buffers use the paint destination's tile bounds. A flat
        # isolated image paints inside its own layer and composites without AA.
        def tile_scanlines(w: int, h: int) -> int:
            columns, rows = (w + tile - 1) // tile, (h + tile - 1) // tile
            return 3 * rows * (w + columns)

        root_scanlines = tile_scanlines(width, height)
        scanline_allocation = root_scanlines + sum(
            root_scanlines
            if layer.operator == "image"
            else tile_scanlines(layer.width, layer.height)
            * (5 if layer.operator == "image_effects" else 1)
            for layer in model.layers
        )
    peak = decode + max(2 * stage, stage + max((c[1] for c in nodes), default=0)) + scanline_live
    # Stage allocation and the later PNG unassociation copy are serial with
    # intermediate layers, but both contribute to cumulative allocation volume.
    allocation = decode + 2 * stage + sum(c[2] for c in nodes) + scanline_allocation
    maximum = max(
        [
            stage,
            *(p.source_bytes for p in model.layers),
            model.max_decode_buffer,
            2 * (min(x, tile) + 1),
        ]
    )
    return SvgCost(
        peak, allocation, maximum, decode, scanline_live, scanline_allocation, tuple(model.layers)
    )


def _check_frames(frames: Sequence[JsonObject], max_drawables: int) -> None:
    if type(frames) not in (list, tuple) or len(frames) > 4:
        raise ValueError("SVG rendering requires at most four scene frames")
    contributions = 0
    for frame in frames:
        if type(frame) is not dict or type(frame.get("drawables")) is not list:
            raise ValueError("SVG rendering requires frame drawable lists")
        if len(frame["drawables"]) > max_drawables:
            raise ValueError(f"SVG scene exceeds {max_drawables} drawables")
        for row in frame["drawables"]:
            if row.get("kind") == "text":
                contributions += len(row["text_run"]["contributions"])
                if contributions > MAX_GEOMETRY_GLYPHS:
                    raise ValueError("SVG resource proof exceeds its glyph bound")


def visible_timeline_frames(
    frames: Sequence[JsonObject], *, viewport: tuple[int, int, int, int] | None = None
) -> list[JsonObject]:
    """Keep draw order and omit images proved invisible in the canvas."""
    _check_frames(frames, 1024)
    if (
        len(frames) != 1
        or frames[0].get("composition_profile") != ENCODED_PROFILE
        or frames[0].get("passes") != []
        or any(row.get("kind") != "image" for row in frames[0]["drawables"])
    ):
        raise ValueError(
            "Timeline rendering requires one ordered image frame without isolation passes"
        )
    frame = frames[0]
    visible = []
    for row in frame["drawables"]:
        opacity = row.get("opacity")
        if type(opacity) in (int, float) and opacity == 0:
            continue
        if viewport is not None:
            cw, ch, ow, oh = viewport
            matrix = row.get("map")
            if cw * oh == ch * ow and type(matrix) is dict:
                tx, ty = matrix.get("tx"), matrix.get("ty")
                # A centered image whose mapped origin is on the canvas
                # already has a point inside the viewport.
                if (
                    isinstance(tx, (int, float))
                    and isinstance(ty, (int, float))
                    and 0 <= tx <= cw
                    and 0 <= ty <= ch
                ):
                    visible.append(row)
                    continue
            box = sampled_row_bounds(
                row,
                canvas_width=cw,
                canvas_height=ch,
                output_width=ow,
                output_height=oh,
            ).overall
            # Allow the same rasterization halo as the unfiltered surface proof.
            if box is not None and (
                box[2] < -4 or box[3] < -4 or box[0] > ow + 4 or box[1] > oh + 4
            ):
                continue
        visible.append(row)
    return [{**frame, "drawables": visible}]


def cost_frames(
    canvas_width: int,
    canvas_height: int,
    frames: Sequence[JsonObject],
    *,
    output_width: int,
    output_height: int,
    fitted_viewport: bool = False,
    flat_image_timeline: bool = False,
    viewport_clips_flat_images: bool = False,
    crop_flat_layers: bool = False,
) -> SvgCost:
    """Estimate SVG resource use for the sampled frames on the output grid."""
    if crop_flat_layers and not viewport_clips_flat_images:
        raise ValueError("Cropped layers require the qualified flat-image viewport")
    if viewport_clips_flat_images and (
        not flat_image_timeline
        or fitted_viewport
        or output_width * canvas_height != output_height * canvas_width
    ):
        raise ValueError("Viewport clipping requires a proportionally scaled flat image timeline")
    max_drawables = 1024 if flat_image_timeline else 64
    if flat_image_timeline:
        viewport = (
            None if fitted_viewport else (canvas_width, canvas_height, output_width, output_height)
        )
        frames = visible_timeline_frames(frames, viewport=viewport)
    else:
        _check_frames(frames, max_drawables)
    geometry = [
        [
            sampled_row_bounds(
                row,
                canvas_width=canvas_width,
                canvas_height=canvas_height,
                output_width=output_width,
                output_height=output_height,
            )
            for row in frame["drawables"]
        ]
        for frame in frames
    ]
    return _cost(
        output_width,
        output_height,
        frames,
        geometry,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
        fitted_viewport=fitted_viewport,
        max_drawables=max_drawables,
        sampled_flat_images=flat_image_timeline,
        viewport_clips_flat_images=viewport_clips_flat_images,
        crop_flat_layers=crop_flat_layers,
    )


def cost_selection(
    scenes: Sequence[ValidatedDrawScene],
    selection: Sequence[tuple[int, int]],
    *,
    output_width: int,
    output_height: int,
    fitted_viewport: bool = False,
    geometry_overrides: Mapping[tuple[int, int], RowBounds] | None = None,
) -> SvgCost:
    """Structural bound before native evaluation, including empty clip scenes."""
    from beatwright.render.scene import AffineDrawable

    if len(scenes) > 4 or len(selection) > 256:
        raise ValueError("SVG resource selection exceeds four scenes or 256 rows")
    glyphs = 0
    for si, ri in selection:
        run = getattr(scenes[si].rects[ri], "text_run", None)
        glyphs += len(run.contributions) if run is not None else 0
        if glyphs > MAX_GEOMETRY_GLYPHS:
            raise ValueError("SVG resource proof exceeds its glyph bound")
    frames, geometry = [], []
    proof_cache: _GraphCache = {}
    for si, scene in enumerate(scenes):
        indices = tuple(ri for sj, ri in selection if sj == si)
        rows, boxes = [], []
        for ri in indices:
            row = scene.rects[ri]
            item = {"kind": getattr(row, "kind", "rect")}
            if item["kind"] == "image":
                if not isinstance(row, AffineDrawable) or row.asset is None:
                    raise ValueError("Image rows require a captured asset")
                item["asset"] = asdict(row.asset)
            elif item["kind"] == "text":
                if not isinstance(row, AffineDrawable) or row.text_run is None:
                    raise ValueError("Text rows require a prepared run")
                item["text_run"] = row.text_run.to_dict()
            rows.append(item)
            override = (geometry_overrides or {}).get((si, ri))
            boxes.append(
                override
                if override is not None
                else structural_row_bounds(
                    scene,
                    row,
                    canvas_width=scene.canvas_width,
                    canvas_height=scene.canvas_height,
                    output_width=output_width,
                    output_height=output_height,
                    _cache=proof_cache,
                )
            )
        frame: JsonObject = {"drawables": rows}
        if scene.composition:
            frame["composition_profile"] = scene.composition.profile
            passes = []
            for p in scene.composition.passes:
                covered = [i for i, ri in enumerate(indices) if p.first <= ri < p.end]
                if covered:
                    passes.append(
                        {
                            "id": p.id,
                            "first": covered[0],
                            "end": covered[-1] + 1,
                            "parent_id": p.parent_id,
                        }
                    )
            frame["passes"] = passes
        frames.append(frame)
        geometry.append(boxes)
    return _cost(
        output_width,
        output_height,
        frames,
        geometry,
        canvas_width=scenes[0].canvas_width if scenes else output_width,
        canvas_height=scenes[0].canvas_height if scenes else output_height,
        fitted_viewport=fitted_viewport,
    )
