"""SVG delivery of the encoded-sRGB native composition frame profile."""

from __future__ import annotations

import base64
import math
from pathlib import Path
from typing import Self

from beatwright.model import JsonObject
from beatwright.render.images import read_image

PROFILE = "encoded_srgb_source_over_v1"
RASTER_BACKEND = "resvg_py_static_transparent_v2"
MAX_EMBEDDED_PNG_BYTES = 32 * 1024 * 1024
MAX_SVG_CHARS = 64 * 1024 * 1024


class EmbeddedImages:
    """Capture each PNG once, centered in intrinsic pixel coordinates.

    A unit-square definition would introduce a binary32 reciprocal in SVG's
    bitmap normalization, filtering even an otherwise exact 1:1 placement.
    """

    def __init__(self: Self, directory: Path | None, chunks: list[str]) -> None:
        self.directory: Path | None = directory
        self.chunks = chunks
        self.by_hash: dict[str, tuple[tuple[object, object], str]] = {}
        self.total_bytes = 0

    def reference(self: Self, descriptor: JsonObject) -> str:
        """Embed a verified image once by digest and return its SVG ID."""
        if self.directory is None:
            raise ValueError("Image rendering requires its captured build directory")
        digest = descriptor["capture_sha256"]
        existing = self.by_hash.get(digest)
        if existing is not None:
            dimensions, identity = existing
            if (descriptor["pixel_width"], descriptor["pixel_height"]) != dimensions:
                raise ValueError("Conflicting captured image dimensions share a hash")
            return identity
        data = read_image(self.directory, descriptor)
        if self.total_bytes + len(data) > MAX_EMBEDDED_PNG_BYTES:
            raise ValueError("Composition SVG exceeds 32 MiB of unique captured PNG bytes")
        self.total_bytes += len(data)
        identity = f"composition-image-{len(self.by_hash)}"
        self.by_hash[digest] = (
            (descriptor["pixel_width"], descriptor["pixel_height"]),
            identity,
        )
        encoded = base64.b64encode(data).decode("ascii")
        width, height = descriptor["pixel_width"], descriptor["pixel_height"]
        self.chunks.append(
            f'<defs><image id="{identity}" x="{-width / 2!r}" y="{-height / 2!r}" '
            f'width="{width}" height="{height}" '
            f'preserveAspectRatio="none" href="data:image/png;base64,{encoded}"/></defs>'
        )
        return identity


def tinted_image_count(frame: JsonObject) -> int:
    """Count SVG color-matrix surfaces, including separately tinted repeated assets."""
    return sum(
        row["kind"] == "image" and any(row["color"][channel] != 1 for channel in "rgb")
        for row in frame["drawables"]
    )


def _number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Composition {name} must be finite")
    if not math.isfinite(value):
        raise ValueError(f"Composition {name} must be finite")
    return float(value)


def _unit(value: object, name: str) -> float:
    number = _number(value, name)
    if not 0 <= number <= 1:
        raise ValueError(f"Composition {name} must be within 0..1")
    return number


def _color(row: JsonObject) -> JsonObject:
    color = row.get("color")
    if type(color) is not dict or set(color) != {"r", "g", "b", "a", "space"}:
        raise ValueError("Composition drawable requires RGBA color and space")
    if color["space"] != "encoded_srgb":
        raise ValueError("Composition drawable requires encoded_srgb color")
    for channel in "rgba":
        _unit(color[channel], f"color.{channel}")
    return color


def _rgb_hex(color: JsonObject) -> str:
    return "#" + "".join(f"{round(color[channel] * 255):02x}" for channel in "rgb")


def _matrix(row: JsonObject) -> str:
    matrix = row.get("map")
    if type(matrix) is not dict or set(matrix) != {"a", "b", "c", "d", "tx", "ty"}:
        raise ValueError("Composition drawable requires an affine map")
    return (
        "matrix("
        + " ".join(
            repr(_number(matrix[key], f"map.{key}")) for key in ("a", "b", "c", "d", "tx", "ty")
        )
        + ")"
    )


def _intersection(
    bounds: tuple[int, int, int, int], parent: tuple[int, int, int, int]
) -> tuple[int, int, int, int]:
    x = max(bounds[0], parent[0])
    y = max(bounds[1], parent[1])
    right = min(bounds[0] + bounds[2], parent[0] + parent[2])
    bottom = min(bounds[1] + bounds[3], parent[1] + parent[3])
    return x, y, max(0, right - x), max(0, bottom - y)


def _bounds(pass_: JsonObject) -> tuple[int, int, int, int]:
    source = pass_.get("bounds")
    if type(source) is not dict or set(source) != {"x", "y", "width", "height"}:
        raise ValueError("Composition pass requires canvas-space bounds")
    bounds = tuple(source[key] for key in ("x", "y", "width", "height"))
    if any(type(value) is not int for value in bounds) or bounds[2] <= 0 or bounds[3] <= 0:
        raise ValueError("Composition pass bounds must be an integer rectangle")
    return bounds


def _append_text(
    chunks: list[str], row: JsonObject, *, images: EmbeddedImages, prefix: str, index: int
) -> None:
    from beatwright.model.text_runs import TextRun

    run = TextRun.from_dict(row["text_run"])
    paints = row["paints"]
    if type(paints) is not list or len(paints) != len(run.active_slots):
        raise ValueError("Text run requires one sampled paint per active slot")
    paints = [_color({"color": paint}) for paint in paints]
    opacity = _unit(row.get("opacity"), "drawable opacity")
    scale = run.font_size / run.pixel_em
    chunks.append(f'<g transform="{_matrix(row)} scale({scale!r})" opacity="{opacity!r}">')
    for glyph_index, glyph in enumerate(run.contributions):
        asset = run.masks[glyph.mask_index]
        descriptor = {
            "source_ref": asset.source_ref,
            "capture_sha256": asset.capture_sha256,
            "pixel_width": asset.pixel_width,
            "pixel_height": asset.pixel_height,
        }
        image_id = images.reference(descriptor)
        mask_id = f"{prefix}-text-{index}-{glyph_index}"
        w, h = asset.pixel_width, asset.pixel_height
        x, y = glyph.left, glyph.top
        chunks.append(
            f'<defs><mask id="{mask_id}" maskUnits="userSpaceOnUse" '
            f'x="{x}" y="{y}" width="{w}" height="{h}" mask-type="alpha">'
            f'<use href="#{image_id}" transform="translate({x + w / 2!r} {y + h / 2!r})"/>'
            "</mask></defs>"
        )
        paint = paints[glyph.slot]
        chunks.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" '
            f'fill="{_rgb_hex(paint)}" opacity="{paint["a"]!r}" mask="url(#{mask_id})"/>'
        )
    chunks.append("</g>")


def _append_drawable(
    chunks: list[str], row: JsonObject, *, images: EmbeddedImages, prefix: str, index: int
) -> None:
    if row.get("kind") == "text":
        _append_text(chunks, row, images=images, prefix=prefix, index=index)
        return
    color = _color(row)
    opacity = _unit(row.get("opacity"), "drawable opacity") * color["a"]
    width = _number(row.get("width"), "drawable width")
    height = _number(row.get("height"), "drawable height")
    if width < 0 or height < 0:
        raise ValueError("Composition drawable dimensions must be nonnegative")
    geometry = (
        f'x="{-width / 2!r}" y="{-height / 2!r}" width="{width!r}" '
        f'height="{height!r}" transform="{_matrix(row)}" opacity="{opacity!r}"'
    )
    if row.get("kind") == "rect":
        chunks.append(f'<rect {geometry} fill="{_rgb_hex(color)}"/>')
    elif row.get("kind") == "image":
        image_id = images.reference(row["asset"])
        tint = tuple(color[channel] for channel in "rgb")
        filter_attribute = ""
        if tint != (1, 1, 1):
            identity = f"{prefix}-tint-{index}"
            values = " ".join(
                [
                    f"{tint[0]} 0 0 0 0",
                    f"0 {tint[1]} 0 0 0",
                    f"0 0 {tint[2]} 0 0",
                    "0 0 0 1 0",
                ]
            )
            chunks.append(
                f'<defs><filter id="{identity}" x="0" y="0" width="1" height="1" '
                f'color-interpolation-filters="sRGB"><feColorMatrix type="matrix" '
                f'values="{values}"/></filter></defs>'
            )
            filter_attribute = f' filter="url(#{identity})"'
        chunks.append(
            f'<use href="#{image_id}" transform="{_matrix(row)} '
            f"scale({width / row['asset']['pixel_width']!r} "
            f'{height / row["asset"]["pixel_height"]!r})" '
            f'opacity="{opacity!r}"{filter_attribute}/>'
        )
    else:
        raise ValueError(f"Unsupported composition drawable kind {row.get('kind')!r}")


def append_composition_frame_svg(
    chunks: list[str],
    frame: JsonObject,
    width: int,
    height: int,
    *,
    images: EmbeddedImages,
    frame_index: int,
) -> None:
    """Append one validated active display list, preserving pass draw positions."""
    if frame.get("composition_profile") != PROFILE:
        raise ValueError("Unsupported native composition profile")
    drawables = frame["drawables"]
    passes = frame.get("passes", [])
    if type(drawables) is not list or type(passes) is not list:
        raise ValueError("Composition frame requires drawable and pass lists")
    by_id: dict[str, JsonObject] = {}
    children: dict[str | None, list[JsonObject]] = {None: []}
    for pass_ in passes:
        identity = pass_.get("id")
        if type(identity) is not str or not identity or identity in by_id:
            raise ValueError("Composition passes require unique IDs")
        first, end = pass_.get("first"), pass_.get("end")
        if type(first) is not int or type(end) is not int or not 0 <= first < end <= len(drawables):
            raise ValueError("Composition pass requires a valid drawable range")
        _unit(pass_.get("opacity"), "pass opacity")
        _bounds(pass_)
        by_id[identity] = pass_
        children[identity] = []
    for pass_ in passes:
        parent = pass_.get("parent_id")
        if parent not in children:
            raise ValueError("Composition pass parent is missing")
        children[parent].append(pass_)
    prefix = f"composition-{frame_index}"
    opened = set()
    opening_order = []

    def render_scope(
        parent_id: str | None, start: int, end: int, clip: tuple[int, int, int, int]
    ) -> None:
        immediate = children[parent_id]
        cursor = start
        for pass_ in immediate:
            first, last = pass_["first"], pass_["end"]
            if first < cursor or last > end:
                raise ValueError("Composition passes must be nested and noninterleaving")
            for index in range(cursor, first):
                _append_drawable(
                    chunks, drawables[index], images=images, prefix=prefix, index=index
                )
            identity = pass_["id"]
            if identity in opened:
                raise ValueError("Composition pass cycle")
            opened.add(identity)
            opening_order.append(identity)
            clipped = _intersection(_bounds(pass_), clip)
            clip_id = f"{prefix}-clip-{len(opened)}"
            chunks.append(
                f'<defs><clipPath id="{clip_id}" clipPathUnits="userSpaceOnUse">'
                f'<rect x="{clipped[0]}" y="{clipped[1]}" width="{clipped[2]}" '
                f'height="{clipped[3]}"/></clipPath></defs>'
            )
            chunks.append(f'<g clip-path="url(#{clip_id})" opacity="{pass_["opacity"]!r}">')
            render_scope(identity, first, last, clipped)
            chunks.append("</g>")
            cursor = last
        for index in range(cursor, end):
            _append_drawable(chunks, drawables[index], images=images, prefix=prefix, index=index)

    render_scope(None, 0, len(drawables), (0, 0, width, height))
    if len(opened) != len(passes):
        raise ValueError("Composition pass graph is disconnected")
    if opening_order != [pass_["id"] for pass_ in passes]:
        raise ValueError("Composition passes must use canonical preorder")
