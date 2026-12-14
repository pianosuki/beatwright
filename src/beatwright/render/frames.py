"""Inspect captured scenes and render exact stills."""

from __future__ import annotations

import base64
import hashlib
import math
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from fractions import Fraction
from pathlib import Path
from typing import Protocol, Self, cast

from beatwright.model import JsonObject
from beatwright.model.temporal import Side
from beatwright.project.canvas import canvas_size
from beatwright.render.composition_svg import EmbeddedImages
from beatwright.render.svg_resources import SvgCost


class CompiledBuild(Protocol):
    """Published build fields and sampling methods used by the renderer."""

    @property
    def id(self: Self) -> str:
        """Return the publication identity."""
        ...

    @property
    def root(self: Self) -> Path:
        """Return the directory that holds the published generation."""
        ...

    @property
    def project(self: Self) -> Mapping[str, object]:
        """Return the project record the build was compiled from."""
        ...

    def preview_scenes(self: Self) -> list[JsonObject]:
        """Return scene descriptors for the browser."""
        ...

    def scenes(self: Self) -> dict[str, JsonObject]:
        """Return the scene records in compilation order."""
        ...

    def draw_frame(self: Self, scene_id: str, time_ms: Fraction | int | str | float) -> JsonObject:
        """Sample one scene at one instant."""
        ...

    def draw_frames(
        self: Self, time_ms: Fraction | int | str | float, *, side: Side | None = None
    ) -> list[dict[str, object]]:
        """Sample every scene at the same instant in draw order."""
        ...


def scene_list(build: CompiledBuild) -> JsonObject:
    """List the current compiled scenes and the generation they belong to."""
    return {"build_id": build.id, "scenes": build.preview_scenes()}


def scene_inspect(
    build: CompiledBuild,
    scene_id: str,
    time_ms: Fraction | str | float | None = None,
    element_id: str | None = None,
) -> JsonObject:
    """Inspect a scene and optionally sample one of its drawables."""
    scene = next((scene for scene in build.scenes().values() if scene["id"] == scene_id), None)
    if scene is None:
        raise ValueError(f"Unknown scene ID {scene_id}")
    result: JsonObject = {"scene": scene, "build_id": build.id}
    if time_ms is not None:
        result["frame"] = build.draw_frame(scene_id, time_ms)
    if element_id is not None:
        if time_ms is None:
            raise ValueError("Choose a time to inspect a drawable")
        result["element"] = inspect_draw_element(scene, element_id, result["frame"])
    return result


def inspect_draw_element(scene: JsonObject, element_id: str, frame: JsonObject) -> JsonObject:
    """Combine a drawable's authored bindings with its sampled state."""
    authored = next((rect for rect in scene["drawables"] if rect["id"] == element_id), None)
    if authored is None:
        raise ValueError(f"Unknown drawable ID {element_id}")
    rendered = next((rect for rect in frame["drawables"] if rect["id"] == element_id), None)
    window = authored.get("exact_window", scene["exact_window"])

    def hint(value: JsonObject) -> float:
        return float(Fraction(int(value["numerator"]), int(value["denominator"])))

    result = {
        "time_ms": frame["time_ms"],
        "authored": authored,
        "rendered": rendered,
        "active": rendered is not None,
        "effective_interval": {"start_ms": hint(window["start"]), "end_ms": hint(window["end"])},
        "exact_window": window,
    }
    source = next(
        (
            record
            for record in scene.get("text_sources", {}).get("records", [])
            if record["drawable_id"] == element_id
        ),
        None,
    )
    if source is not None:
        result["text_source"] = source
    return result


def render_build_svg(build: CompiledBuild, time_ms: Fraction | str | float) -> str:
    """Render the sampled scenes of a captured build as one SVG."""
    return render_draw_frames_svg(
        *canvas_size(build.project), build.draw_frames(time_ms), directory=build.root
    )


def admit_draw_frame_set(
    width: int,
    height: int,
    frames: Sequence[JsonObject],
    *,
    output_width: int,
    output_height: int,
    fitted_viewport: bool = False,
    flat_image_timeline: bool = False,
    viewport_clips_flat_images: bool = False,
    crop_flat_layers: bool = False,
) -> SvgCost:
    """Admit the complete sampled frame set before rendering or cache reuse."""
    from beatwright.render.svg_resources import admit_cost, cost_frames

    cost = cost_frames(
        width,
        height,
        frames,
        output_width=output_width,
        output_height=output_height,
        fitted_viewport=fitted_viewport,
        flat_image_timeline=flat_image_timeline,
        viewport_clips_flat_images=viewport_clips_flat_images,
        crop_flat_layers=crop_flat_layers,
    )
    admit_cost(cost)
    _admit_logical_draw_work(
        width,
        height,
        frames,
        output_width,
        output_height,
        flat_cost=cost if viewport_clips_flat_images else None,
    )
    return cost


def _admit_logical_draw_work(
    width: int,
    height: int,
    frames: Sequence[JsonObject],
    output_width: int,
    output_height: int,
    *,
    flat_cost: SvgCost | None = None,
) -> None:
    """Retain the separate logical pass/text policy beside physical buffers."""
    from beatwright.model.composition import (
        MAX_PASS_WORK_PIXELS,
        MAX_SURFACE_PIXELS,
        surface_admission,
    )
    from beatwright.model.text_runs import TextRun
    from beatwright.render.composition_svg import tinted_image_count

    stage = output_width * output_height
    if flat_cost is not None:
        # Flat images have no text or isolation passes. A color matrix works
        # on its proven layer region, including the physical model's halo.
        areas = [
            layer.width * layer.height
            for layer in flat_cost.layers
            if layer.operator == "image_effects"
        ]
        if (
            stage + 2 * max(areas, default=0) > MAX_SURFACE_PIXELS
            or sum(areas) > MAX_PASS_WORK_PIXELS
        ):
            raise ValueError("Composition exceeds the logical flat image tint budget")
        return
    work = 0
    for frame in frames:
        if "composition_profile" not in frame:
            continue
        tint_count = tinted_image_count(frame)
        runs = [TextRun.from_dict(r["text_run"]) for r in frame["drawables"] if r["kind"] == "text"]
        scratch = max(
            (
                run.capture_pixels
                + 2 * max((m.pixel_width * m.pixel_height for m in run.masks), default=0)
                for run in runs
            ),
            default=0,
        )
        logical = surface_admission(
            width,
            height,
            frame["passes"],
            output_width=output_width,
            output_height=output_height,
            tint_pixels=max(stage if tint_count else 0, (scratch + 1) // 2),
            conservative_full_surfaces=True,
        )
        work += logical["work_pixels"] + tint_count * stage
        work += sum(run.draw_pixels + run.capture_pixels for run in runs)
    if work > MAX_PASS_WORK_PIXELS:
        raise ValueError("Composition exceeds 32 Mi-pixel total logical pass/text work")


def render_draw_frames_svg(
    width: int,
    height: int,
    frames: Sequence[JsonObject],
    *,
    directory: Path | None = None,
    pixel_scale: float = 1,
    transparent: bool = False,
    flat_image_timeline: bool = False,
    output_size: tuple[int, int] | None = None,
    crop_flat_layers: bool = False,
) -> str:
    """Prepare raster input using timed values already sampled by the shared evaluator."""
    if type(transparent) is not bool:
        raise TypeError("transparent requires bool")
    if pixel_scale <= 0 or not math.isfinite(pixel_scale):
        raise ValueError("Composition pixel scale must be finite and positive")
    output_width = math.ceil(width * pixel_scale)
    output_height = math.ceil(height * pixel_scale)
    svg_width, svg_height = width, height
    if output_size is not None:
        if pixel_scale != 1:
            raise ValueError("Choose explicit output dimensions or a scale factor")
        output_width, output_height = output_size
        if any(type(value) is not int or not 1 <= value <= 16384 for value in output_size):
            raise ValueError("Composition output dimensions are invalid")
        svg_width, svg_height = output_size
    if flat_image_timeline:
        from beatwright.render.svg_resources import visible_timeline_frames

        frames = visible_timeline_frames(
            frames,
            viewport=(
                width,
                height,
                output_width,
                output_height,
            ),
        )
    has_composition = any("composition_profile" in frame for frame in frames)
    # The root viewport matches the logical canvas under a proportional fit.
    viewport_clips_flat_images = flat_image_timeline and pixel_scale == 1
    needs_canvas_clip = has_composition and not viewport_clips_flat_images
    admit_draw_frame_set(
        width,
        height,
        frames,
        output_width=output_width,
        output_height=output_height,
        flat_image_timeline=flat_image_timeline,
        viewport_clips_flat_images=viewport_clips_flat_images,
        crop_flat_layers=crop_flat_layers,
    )
    chunks = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{svg_width}" height="{svg_height}" viewBox="0 0 {width} {height}" overflow="hidden">',
    ]
    if not transparent:
        chunks.append('<rect width="100%" height="100%" fill="#0c1520"/>')
    images: EmbeddedImages | None = None
    if has_composition or transparent:
        from beatwright.render.composition_svg import EmbeddedImages

        images = EmbeddedImages(directory, chunks)
    if needs_canvas_clip:
        chunks.append(
            '<defs><clipPath id="composition-canvas-clip" clipPathUnits="userSpaceOnUse">'
            f'<rect x="0" y="0" width="{width}" height="{height}"/>'
            '</clipPath></defs><g clip-path="url(#composition-canvas-clip)">'
        )
    for frame_index, frame in enumerate(frames):
        if "composition_profile" in frame:
            from beatwright.render.composition_svg import append_composition_frame_svg

            append_composition_frame_svg(
                chunks,
                frame,
                width,
                height,
                images=cast("EmbeddedImages", images),
                frame_index=frame_index,
            )
        else:
            _append_flat_frame_svg(chunks, frame, directory=directory, images=images)
    if needs_canvas_clip:
        chunks.append("</g>")
    chunks.append("</svg>\n")
    if has_composition or transparent:
        from beatwright.render.composition_svg import MAX_SVG_CHARS

        if sum(map(len, chunks)) > MAX_SVG_CHARS:
            raise ValueError("Composition SVG exceeds 64 MiB serialized output")
    return "".join(chunks)


def _append_flat_frame_svg(
    chunks: list[str],
    frame: JsonObject,
    *,
    directory: Path | None,
    images: EmbeddedImages | None = None,
) -> None:
    for rect in frame["drawables"]:
        if "map" in rect:
            matrix = rect["map"]
            transform = (
                "matrix("
                + " ".join(repr(matrix[key]) for key in ("a", "b", "c", "d", "tx", "ty"))
                + ")"
            )
            geometry = (
                f'x="{-rect["width"] / 2!r}" y="{-rect["height"] / 2!r}" '
                f'width="{rect["width"]!r}" height="{rect["height"]!r}" '
                f'transform="{transform}" opacity="{rect["opacity"]!r}"'
            )
            if rect["kind"] == "rect":
                chunks.append(f'<rect {geometry} fill="{rect["fill"]}"/>')
            else:
                if images is not None:
                    image_id = images.reference(rect["asset"])
                    chunks.append(
                        f'<use href="#{image_id}" transform="{transform} '
                        f"scale({rect['width'] / rect['asset']['pixel_width']!r} "
                        f'{rect["height"] / rect["asset"]["pixel_height"]!r})" '
                        f'opacity="{rect["opacity"]!r}"/>'
                    )
                    continue
                from beatwright.render.images import read_image

                if directory is None:
                    raise ValueError("Image rendering requires its captured build directory")
                data = base64.b64encode(read_image(directory, rect["asset"])).decode("ascii")
                chunks.append(
                    f'<image {geometry} preserveAspectRatio="none" '
                    f'href="data:image/png;base64,{data}"/>'
                )
            continue
        chunks.append(
            f'<rect x="{rect["center_x"] - rect["width"] / 2!r}" y="{rect["center_y"] - rect["height"] / 2!r}" width="{rect["width"]!r}" height="{rect["height"]!r}" fill="{rect["fill"]}" opacity="{rect["opacity"]!r}"/>'
        )


def render_still(
    directory: Path,
    time_ms: int,
    output: Path,
    *,
    frames: Sequence[JsonObject],
    canvas: tuple[int, int],
    flat_image_timeline: bool = False,
) -> JsonObject:
    """Write a sampled SVG and report its dimensions and digest."""
    if output.suffix.lower() != ".svg":
        raise ValueError("Still output must have an .svg extension")
    image = render_draw_frames_svg(
        *canvas, frames, directory=directory, flat_image_timeline=flat_image_timeline
    )
    return write_still(output, time_ms, image)


def write_still(output: Path, time_ms: int, image: str) -> JsonObject:
    """Write the SVG and return its actual dimensions and digest."""
    if output.suffix.lower() != ".svg":
        raise ValueError("Still output must have an .svg extension")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(image, encoding="utf-8")
    root = ET.fromstring(image)
    return {
        "path": str(output.resolve()),
        "time_ms": time_ms,
        "sha256": hashlib.sha256(image.encode()).hexdigest(),
        "width": int(root.attrib["width"]),
        "height": int(root.attrib["height"]),
    }
