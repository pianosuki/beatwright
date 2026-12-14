"""Logical capture costs, separated from native evaluation and process memory."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Self, cast

from beatwright.render.svg_resources import POLICY, SvgCost, admit_cost, cost_selection

if TYPE_CHECKING:
    from beatwright.render.scene import ImageAsset, ValidatedDrawScene


@dataclass(frozen=True, slots=True)
class CaptureCost:
    """Estimated evaluator, SVG, and raster work for one capture."""

    scene_samples: int
    native_active_rows: int
    native_active_passes: int
    native_plan_instructions: int
    rendered_rows: int
    rendered_passes: int
    image_uses: int
    glyph_uses: int
    embedded_assets: int
    embedded_asset_pixels: int
    backend_decode_pixels_upper_bound: int
    pass_work_pixels: int
    raster_work_pixels: int
    peak_surface_pixels: int
    svg_peak_live_bytes: int = 0
    svg_allocation_bytes: int = 0
    svg_max_buffer_bytes: int = 0
    svg_layer_count: int = 0

    def to_dict(self: Self) -> dict[str, int | str]:
        """Serialize capture costs with the SVG accounting policy."""
        return {"svg_policy": POLICY, **asdict(self)}


def check_sampled_capture(actual: SvgCost, expected: CaptureCost | None) -> None:
    """Enforce the admitted structural byte bound before raster allocation."""
    if expected is None:
        raise ValueError("Capture execution requires an admitted SVG byte bound")
    for name, required, limit in (
        ("live bytes", actual.peak_live_bytes, expected.svg_peak_live_bytes),
        ("allocation bytes", actual.allocation_bytes, expected.svg_allocation_bytes),
        ("single buffer bytes", actual.max_buffer_bytes, expected.svg_max_buffer_bytes),
    ):
        if required > limit:
            raise ValueError(
                f"Sampled SVG {name} exceed admitted capture bound. Required {required}, limit {limit}"
            )


def estimate_capture(
    scenes: Sequence[ValidatedDrawScene],
    selection: Sequence[tuple[int, int]],
    witness: Fraction,
    *,
    width: int,
    height: int,
    instruction_counts: Sequence[int] | None = None,
    fitted_viewport: bool = False,
    reference_centers: Sequence[tuple[int, Fraction, Fraction]] | None = None,
) -> CaptureCost:
    """Estimate one serial capture without assuming reuse across SVG documents.

    A native query includes every active row in a sampled source scene. The SVG gets the
    selected rows, their effective passes and referenced masks. Embedding shares verified PNG
    bytes by digest. The estimate assumes no backend decode reuse and excludes opaque renderer
    and Python RSS.
    """
    from beatwright.render.scene import AffineDrawable

    area = width * height
    samples = active_rows = active_passes = instructions = 0
    row_count = pass_count = image_uses = glyph_uses = 0
    decode_pixels = pass_work = 0
    work = area  # Count the retained crop here. Backend stages and decode are counted below.
    logical_work = 0
    resources: dict[str, ImageAsset] = {}
    for si, scene in enumerate(scenes):
        indices = tuple(ri for sj, ri in selection if sj == si)
        if not indices:
            continue  # An empty profile still clips, with no evaluation or drawing.
        samples += 1
        active = set()
        for ri, row in enumerate(scene.rects):
            window = cast(
                "tuple[Fraction, Fraction]",
                row.exact_window
                if row.exact_window is not None
                else (scene.start_ms, scene.end_ms),
            )
            if window[0] <= witness < window[1]:
                active.add(ri)
        active_rows += len(active)
        instructions += (
            instruction_counts[si]
            if instruction_counts is not None
            else len(json.loads(scene.plan)["instructions"])
        )
        passes = scene.composition.passes if scene.composition else ()
        active_passes += sum(any(ri in active for ri in range(p.first, p.end)) for p in passes)
        selected = set(indices)
        effective = tuple(p for p in passes if any(ri in selected for ri in range(p.first, p.end)))
        rows = tuple(scene.rects[ri] for ri in indices)
        row_count += len(rows)
        pass_count += len(effective)
        runs = [
            row.text_run
            for row in rows
            if isinstance(row, AffineDrawable) and row.text_run is not None
        ]
        images = [
            asset
            for row in rows
            if isinstance(row, AffineDrawable) and (asset := row.asset) is not None
        ]
        image_uses += len(images)
        glyph_uses += sum(len(run.contributions) for run in runs)
        uses = [*images, *(run.masks[g.mask_index] for run in runs for g in run.contributions)]
        for asset in uses:
            previous = resources.setdefault(asset.capture_sha256, asset)
            if (previous.pixel_width, previous.pixel_height) != (
                asset.pixel_width,
                asset.pixel_height,
            ):
                raise ValueError("Conflicting captured image dimensions share a hash")
        decode_pixels += sum(a.pixel_width * a.pixel_height for a in uses)
        if scene.composition:
            from beatwright.model.composition import MAX_PASS_WORK_PIXELS, surface_admission

            scratch = max(
                (
                    run.capture_pixels
                    + 2 * max((m.pixel_width * m.pixel_height for m in run.masks), default=0)
                    for run in runs
                ),
                default=0,
            )
            logical = surface_admission(
                scene.canvas_width,
                scene.canvas_height,
                effective,
                output_width=width,
                output_height=height,
                tint_pixels=max(area if images else 0, (scratch + 1) // 2),
                conservative_full_surfaces=True,
            )
            logical_work += logical["work_pixels"] + len(images) * area
            logical_work += sum(run.draw_pixels + run.capture_pixels for run in runs)
            if logical_work > MAX_PASS_WORK_PIXELS:
                raise ValueError("Composition exceeds 32 Mi-pixel total logical pass/text work")
        work += (len(rows) + sum(len(run.contributions) for run in runs)) * area
        work += sum(run.draw_pixels + run.capture_pixels for run in runs)
    overrides = {}
    if reference_centers is not None:
        from beatwright.render.svg_bounds import sampled_row_bounds

        if len(scenes) != 1:
            raise ValueError("Capture geometry override requires one held rectangle scene")
        scene = scenes[0]
        for index, x, y in reference_centers:
            held = scene.rects[index]
            if (0, index) not in selection or (
                isinstance(held, AffineDrawable) and held.kind != "rect"
            ):
                raise ValueError("Held capture geometry does not match selected rectangles")
            row = scene.rects[index]
            overrides[0, index] = sampled_row_bounds(
                {
                    "kind": "rect",
                    "width": row.width,
                    "height": row.height,
                    "map": {"a": 1, "b": 0, "c": 0, "d": 1, "tx": float(x), "ty": float(y)},
                },
                canvas_width=scene.canvas_width,
                canvas_height=scene.canvas_height,
                output_width=width,
                output_height=height,
            )
    svg = cost_selection(
        scenes,
        selection,
        output_width=width,
        output_height=height,
        fitted_viewport=fitted_viewport,
        geometry_overrides=overrides,
    )
    admit_cost(svg)
    pass_work = (sum(layer.allocation_bytes for layer in svg.layers) + 3) // 4
    # Count every reference for renderer decode work and possible resident images. The embedding
    # cache reuses verified bytes separately.
    return CaptureCost(
        samples,
        active_rows,
        active_passes,
        instructions,
        row_count,
        pass_count,
        image_uses,
        glyph_uses,
        len(resources),
        sum(a.pixel_width * a.pixel_height for a in resources.values()),
        decode_pixels,
        pass_work,
        work + svg.work_pixels,
        max(3 * area, svg.peak_pixels),
        svg.peak_live_bytes,
        svg.allocation_bytes,
        svg.max_buffer_bytes,
        len(svg.layers),
    )
