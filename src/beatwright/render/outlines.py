"""Shape horizontal text and rasterize unhinted glyph outlines.

Coordinates in the frozen run are font units, Y up. Captures use baseline-relative
pixel coordinates, Y down. Source ranges are half-open Python Unicode codepoint
indices. Script items retain complete source context and never depend on paint.
"""

from __future__ import annotations

import hashlib
import io
import math
import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from itertools import groupby
from pathlib import Path
from typing import Self

import regex
import resvg_py
import uharfbuzz as hb
from PIL import Image
from PIL import __version__ as pillow_version

from beatwright.model.curves import Color, ColorSpace
from beatwright.model.paint import MAX_GLYPHS as MAX_GLYPHS
from beatwright.model.paint import MAX_SLOTS as MAX_SLOTS
from beatwright.model.paint import MAX_SPANS as MAX_SPANS
from beatwright.model.paint import PaintPartition as PaintPartition
from beatwright.model.text import reference_features as reference_features
from beatwright.render.images import MAX_PNG_BYTES, MAX_PNG_PIXELS
from beatwright.render.typography import (
    MAX_MASK_HEIGHT,
    MAX_MASK_WIDTH,
    _load_font_bytes,
    layout_direction,
    text_options,
)

type _ScriptItem = tuple[int, int, str]

MAX_OUTLINE_BYTES = 4 * 1024 * 1024
MAX_CAPTURE_PATH_BYTES = 16 * 1024 * 1024
_GRAPHEME = regex.compile(r"\X")
_COMMON = regex.compile(r"[\p{sc=Common}\p{sc=Inherited}]")
_SCRIPTS = {
    tag: regex.compile(rf"\p{{sc={tag}}}")
    for tag in ("Latn", "Grek", "Cyrl", "Arab", "Hebr", "Hani", "Hira", "Kana")
}


@dataclass(frozen=True, slots=True)
class ReferenceGlyph:
    """A shaped glyph with source offsets, pen position, and outline index."""

    glyph_id: int
    start: int
    end: int
    pen_x: int
    pen_y: int
    x_offset: int
    y_offset: int
    x_advance: int
    y_advance: int
    outline_index: int


@dataclass(frozen=True, slots=True)
class GlyphOutline:
    """A glyph's SVG outline and optional font-unit bounds."""

    glyph_id: int
    extents: tuple[int, int, int, int] | None
    path: str


@dataclass(frozen=True, slots=True)
class ReferenceRun:
    """A shaped run with exact source wording and the fonts and libraries that produced it."""

    version: str = field(init=False, default="reference-outline-v1")
    variation_policy: str = field(init=False, default="static-outline-fonts-only")
    offset_unit: str = field(init=False, default="unicode-codepoint")
    # Library identity travels with serialized preparation evidence.
    libraries: tuple[tuple[str, str], ...] = field(
        init=False,
        default=(
            ("uharfbuzz", hb.__version__),
            ("harfbuzz", hb.version_string()),
            ("unicodedata", unicodedata.unidata_version),
            ("regex", regex.__version__),
            ("resvg-py", resvg_py.__version__),
            ("pillow", pillow_version),
        ),
    )
    text: str
    source_sha256: str
    font_ref: str | None
    font_sha256: str
    upem: int
    direction: str
    language: str
    # Source order. Common punctuation inherits the preceding script (leading
    # Common inherits the following script). These are not linguistic boundaries.
    scripts: tuple[tuple[int, int, str], ...]
    grapheme_boundaries: tuple[int, ...]
    glyphs: tuple[ReferenceGlyph, ...]
    outlines: tuple[GlyphOutline, ...]
    features: tuple[tuple[str, int], ...]
    advance: int
    # Union of positioned HB outline extents, in baseline-relative font units, Y up.
    ink_bounds: tuple[int, int, int, int] | None  # x_min, y_min, x_max, y_max


@dataclass(frozen=True, slots=True)
class SourceSpan:
    """Select a paint slot for a source range bound to the wording digest."""

    source_sha256: str
    start: int
    end: int
    slot: int


@dataclass(frozen=True, slots=True)
class ReferenceRaster:
    """Raster bytes and their placement relative to the text origin."""

    left: int
    top: int
    width: int
    height: int
    data: bytes


@dataclass(frozen=True, slots=True)
class GlyphMask(ReferenceRaster):
    """An indexed glyph coverage plane at its raster offset."""

    index: int


def _script(cluster: str) -> str | None:
    scripts = set()
    for char in cluster:
        if _COMMON.fullmatch(char):
            continue
        script = next((tag for tag, pat in _SCRIPTS.items() if pat.fullmatch(char)), None)
        if script is None:
            raise ValueError(f"Unsupported reference script at U+{ord(char):04X}")
        scripts.add(script)
    if len(scripts) > 1:
        raise ValueError("Multiple scripts within one grapheme are unsupported")
    return next(iter(scripts), None)


def _itemize(text: str, direction: str) -> tuple[str, tuple[_ScriptItem, ...], tuple[int, ...]]:
    if type(text) is not str or not 1 <= len(text) <= 2048:
        raise ValueError("Reference text needs 1..2048 Unicode codepoints on one line")
    resolved = layout_direction(text, direction)
    classes = {unicodedata.bidirectional(char) for char in text}
    if any(
        unicodedata.category(char) in {"Cc", "Cf", "Cs", "Cn", "Zl", "Zp"}
        or 0xFE00 <= ord(char) <= 0xFE0F
        or 0xE0100 <= ord(char) <= 0xE01EF
        for char in text
    ):
        raise ValueError(
            "Reference text does not support controls, variation selectors or unassigned characters"
        )
    # Single embedding level only. Even standalone Arabic numbers in an LTR
    # paragraph can induce additional levels for intervening neutral characters.
    if "AN" in classes or ({"L", "EN"} if resolved == "rtl" else {"R", "AL"}) & classes:
        raise ValueError("This reference run requires bidirectional paragraph resolution")
    matches = list(_GRAPHEME.finditer(text))
    scripts = [_script(match.group()) for match in matches]
    previous = next((script for script in scripts if script), "Zyyy")
    for i, script in enumerate(scripts):
        if script:
            previous = script
        scripts[i] = previous
    items = []
    for script, group in groupby(zip(matches, scripts, strict=True), key=lambda pair: pair[1]):
        parts = list(group)
        items.append((parts[0][0].start(), parts[-1][0].end(), script))
    return resolved, tuple(items), (0, *(match.end() for match in matches))


class _PathPen:
    """SVG path syntax from HarfBuzz's own outline callbacks."""

    def __init__(self: Self) -> None:
        self.commands: list[str] = []
        self.exceeded = False

    def _add(self: Self, command: str, points: Sequence[tuple[float, float]]) -> None:
        if len(self.commands) >= 8192:
            self.exceeded = True
            return
        self.commands.append(command + " ".join(str(float(n)) for point in points for n in point))

    def moveTo(self: Self, point: tuple[float, float]) -> None:
        self._add("M", (point,))

    def lineTo(self: Self, point: tuple[float, float]) -> None:
        self._add("L", (point,))

    def qCurveTo(self: Self, *points: tuple[float, float]) -> None:
        self._add("Q", points)

    def curveTo(self: Self, *points: tuple[float, float]) -> None:
        self._add("C", points)

    def closePath(self: Self) -> None:
        self._add("Z", ())


def _shape(
    font: hb.Font,
    codepoints: list[int],
    items: Sequence[_ScriptItem],
    direction: str,
    language: str,
    features: Sequence[tuple[str, int]],
) -> list[tuple[int, int, int, hb.GlyphPosition]] | None:
    glyphs = []
    for start, end, script in items if direction == "ltr" else reversed(items):
        buffer = hb.Buffer()
        buffer.add_codepoints(codepoints, start, end - start)
        buffer.direction, buffer.script, buffer.language = direction, script, language
        buffer.cluster_level = hb.BufferClusterLevel.MONOTONE_GRAPHEMES
        hb.shape(font, buffer, dict(features))
        infos = buffer.glyph_infos
        if not infos or any(info.codepoint == 0 for info in infos):
            return None
        boundaries = sorted({info.cluster for info in infos})
        if boundaries[0] != start:
            raise ValueError("Reference shaping dropped the initial source cluster")
        ends = dict(zip(boundaries, [*boundaries[1:], end], strict=True))
        for info, pos in zip(infos, buffer.glyph_positions, strict=True):
            glyphs.append((info.codepoint, info.cluster, ends[info.cluster], pos))
        if len(glyphs) > MAX_GLYPHS:
            raise ValueError("Reference run exceeds the glyph count limit")
    return glyphs


def prepare_reference_run(
    directory: Path,
    text: str,
    font_ref: str | None = None,
    *,
    direction: str = "auto",
    language: str | None = None,
    fallback_fonts: Sequence[str] = (),
    features: Sequence[tuple[str, int]] = (),
) -> ReferenceRun:
    """Select the first explicit candidate that shapes all exact source codepoints."""
    text_options(direction, language, fallback_fonts)
    if font_ref is not None and (
        type(font_ref) is not str or not re.fullmatch(r"sha256:[0-9a-f]{64}", font_ref)
    ):
        raise ValueError("Invalid font reference")
    features = reference_features(features)
    resolved, items, boundaries = _itemize(text, direction)
    language = language or "und"
    codepoints = list(map(ord, text))
    for selected in dict.fromkeys((font_ref, *fallback_fonts)):
        data = _load_font_bytes(str(directory), selected)
        face = hb.Face(data)
        if (
            face.count != 1
            or not {"glyf", "CFF "} & set(face.table_tags)
            or face.has_var_data
            or {"COLR", "CBDT", "sbix", "SVG ", "EBDT"} & set(face.table_tags)
        ):
            raise ValueError("Reference text requires a static monochrome outline font")
        font = hb.Font(face)
        shaped = _shape(font, codepoints, items, resolved, language, features)
        if shaped is not None:
            break
    else:
        raise ValueError("No chosen font shapes this complete text without missing glyphs")
    glyphs = []
    outline_indices: dict[int, int] = {}
    outlines: list[GlyphOutline] = []
    pen_x = pen_y = outline_bytes = 0
    for gid, start, end, pos in shaped:
        if gid not in outline_indices:
            pen = _PathPen()
            font.draw_glyph_with_pen(gid, pen)
            path = "".join(pen.commands)
            outline_bytes += len(path)
            if pen.exceeded or outline_bytes > MAX_OUTLINE_BYTES:
                raise ValueError("Reference run exceeds the outline complexity limit")
            ext = font.get_glyph_extents(gid)
            if path and ext is None:
                raise ValueError("Reference glyph has no outline extents")
            outline_indices[gid] = len(outlines)
            outlines.append(GlyphOutline(gid, tuple(ext) if ext else None, path))
        glyphs.append(
            ReferenceGlyph(
                gid,
                start,
                end,
                pen_x,
                pen_y,
                pos.x_offset,
                pos.y_offset,
                pos.x_advance,
                pos.y_advance,
                outline_indices[gid],
            )
        )
        pen_x += pos.x_advance
        pen_y += pos.y_advance
    boxes = [
        _glyph_box(glyph, outline.extents)
        for glyph in glyphs
        if (outline := outlines[glyph.outline_index]).path and outline.extents is not None
    ]
    ink = (
        (
            min(b[0] for b in boxes),
            min(b[1] for b in boxes),
            max(b[2] for b in boxes),
            max(b[3] for b in boxes),
        )
        if boxes
        else None
    )
    return ReferenceRun(
        text,
        hashlib.sha256(text.encode()).hexdigest(),
        selected,
        hashlib.sha256(data).hexdigest(),
        face.upem,
        resolved,
        language,
        items,
        boundaries,
        tuple(glyphs),
        tuple(outlines),
        features,
        pen_x,
        ink,
    )


def paint_partitions(
    run: ReferenceRun, spans: Sequence[SourceSpan] = (), *, default_slot: int = 0
) -> tuple[PaintPartition, ...]:
    """Assign a single slot to each visual glyph, including empty outlines."""
    if type(default_slot) is not int or not 0 <= default_slot < MAX_SLOTS:
        raise ValueError("Invalid reference paint slot")
    if not isinstance(spans, (tuple, list)) or len(spans) > MAX_SPANS:
        raise ValueError(f"Reference text supports at most {MAX_SPANS} source spans")
    if any(
        type(span) is not SourceSpan or span.source_sha256 != run.source_sha256 for span in spans
    ):
        raise ValueError("Source span hash differs from the reference wording")
    slots = [default_slot] * len(run.text)
    previous = 0
    for span in spans:
        if type(span.slot) is not int or not 0 <= span.slot < MAX_SLOTS:
            raise ValueError("Invalid reference paint slot")
        if (
            type(span.start) is not int
            or type(span.end) is not int
            or not previous <= span.start < span.end <= len(slots)
        ):
            raise ValueError(
                "Source spans must be ordered, nonoverlapping, nonempty and within the run"
            )
        for boundary in (span.start, span.end):
            if boundary not in run.grapheme_boundaries:
                i = next(i for i, end in enumerate(run.grapheme_boundaries) if end > boundary)
                raise ValueError(
                    f"Source boundary {boundary} splits grapheme [{run.grapheme_boundaries[i - 1]}, {run.grapheme_boundaries[i]})"
                )
            for glyph in run.glyphs:
                if glyph.start < boundary < glyph.end:
                    raise ValueError(
                        f"Source boundary {boundary} splits shaped cluster [{glyph.start}, {glyph.end})"
                    )
        slots[span.start : span.end] = [span.slot] * (span.end - span.start)
        previous = span.end
    parts = []
    first = 0
    for slot, group in groupby(slots[glyph.start] for glyph in run.glyphs):
        stop = first + sum(1 for _ in group)
        parts.append(PaintPartition(first, stop, slot))
        first = stop
    return tuple(parts)


def _glyph_box(
    glyph: ReferenceGlyph, extents: tuple[int, int, int, int]
) -> tuple[int, int, int, int]:
    x, y, w, h = extents
    x += glyph.pen_x + glyph.x_offset
    y += glyph.pen_y + glyph.y_offset
    return min(x, x + w), min(y, y + h), max(x, x + w), max(y, y + h)


def _bounds(
    glyph: ReferenceGlyph, extents: tuple[int, int, int, int], scale: float
) -> tuple[int, int, int, int]:
    xmin, ymin, xmax, ymax = _glyph_box(glyph, extents)
    return (
        math.floor(xmin * scale) - 1,
        math.floor(-ymax * scale) - 1,
        math.ceil(xmax * scale) + 1,
        math.ceil(-ymin * scale) + 1,
    )


def _check_bounds(width: int, height: int) -> None:
    if width > MAX_MASK_WIDTH or height > MAX_MASK_HEIGHT or width * height > MAX_PNG_PIXELS:
        raise ValueError(
            f"Reference raster {width}x{height} exceeds capture dimensions {MAX_MASK_WIDTH}x{MAX_MASK_HEIGHT} or pixel budget {MAX_PNG_PIXELS}"
        )


def _png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


@dataclass(frozen=True, slots=True)
class ReferenceCaptureCost:
    """The contribution, outline, and pixel work charged for a reference run."""

    contributions: int
    draw_pixels: int
    assembly_pixels: int
    outline_bytes: int


def _capture_plan(
    run: ReferenceRun, pixel_em: int
) -> tuple[float, list[tuple[int, int, int, int, int]], ReferenceCaptureCost]:
    if type(pixel_em) is not int or not 1 <= pixel_em <= 4096:
        raise ValueError("Reference pixel_em must be an integer in 1..4096")
    scale = pixel_em / run.upem
    plan = []
    pixels = path_bytes = 0
    for index, glyph in enumerate(run.glyphs):
        outline = run.outlines[glyph.outline_index]
        if not outline.path:
            continue
        path_bytes += len(outline.path)
        if path_bytes > MAX_CAPTURE_PATH_BYTES:
            raise ValueError(
                f"Reference glyphs exceed aggregate outline draw budget ({path_bytes} > {MAX_CAPTURE_PATH_BYTES})"
            )
        if outline.extents is None:
            raise ValueError("Reference glyph has no outline extents")
        left, top, right, bottom = _bounds(glyph, outline.extents, scale)
        width, height = right - left, bottom - top
        _check_bounds(width, height)
        pixels += width * height
        if pixels > MAX_PNG_PIXELS:
            raise ValueError(
                f"Reference glyph masks exceed aggregate pixel budget ({pixels} > {MAX_PNG_PIXELS})"
            )
        plan.append((index, left, top, right, bottom))
    width = height = 1
    if plan:
        width = max(row[3] for row in plan) - min(row[1] for row in plan)
        height = max(row[4] for row in plan) - min(row[2] for row in plan)
        _check_bounds(width, height)
    return scale, plan, ReferenceCaptureCost(len(plan), pixels, width * height, path_bytes)


def raster_reference_glyphs(
    run: ReferenceRun,
    *,
    pixel_em: int,
    admit_plan: Callable[[ReferenceCaptureCost], None] | None = None,
) -> tuple[GlyphMask, ...]:
    """Capture each outline on the same baseline-registered pixel grid.

    Both the combined extent and every mask are checked before any allocation.
    """
    scale, plan, cost = _capture_plan(run, pixel_em)
    if admit_plan is not None:
        admit_plan(cost)
    masks = []
    size = 0
    for index, left, top, right, bottom in plan:
        glyph = run.glyphs[index]
        outline = run.outlines[glyph.outline_index]
        width, height = right - left, bottom - top
        x = (glyph.pen_x + glyph.x_offset) * scale - left
        y = -(glyph.pen_y + glyph.y_offset) * scale - top
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">'
            f'<path transform="matrix({scale} 0 0 {-scale} {x} {y})" fill="white" d="{outline.path}"/></svg>'
        )
        png = resvg_py.svg_to_bytes(svg_string=svg, skip_system_fonts=True)
        with Image.open(io.BytesIO(png)) as decoded:
            coverage = decoded.convert("RGBA").getchannel("A")
        box = coverage.getbbox()
        if not box:
            continue
        white = Image.new("RGBA", (box[2] - box[0], box[3] - box[1]), "white")
        white.putalpha(coverage.crop(box))
        data = _png(white)
        size += len(data)
        if size > MAX_PNG_BYTES:
            raise ValueError("Reference glyph masks exceed aggregate PNG byte budget")
        masks.append(GlyphMask(left + box[0], top + box[1], white.width, white.height, data, index))
    return tuple(masks)


def _ink(value: Color | str) -> tuple[tuple[int, int, int], float]:
    if isinstance(value, Color) and value.space is ColorSpace.ENCODED_SRGB:
        red, green, blue = (round(255 * v) for v in (value.r, value.g, value.b))
        return (red, green, blue), value.a
    if type(value) is str and re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        red, green, blue = bytes.fromhex(value[1:])
        return (red, green, blue), 1.0
    raise ValueError("Reference ink requires encoded_srgb Color or #RRGGBB")


def raster_reference_run(
    run: ReferenceRun,
    *,
    pixel_em: int,
    spans: Sequence[SourceSpan] = (),
    palette: Sequence[Color | str] = ("#ffffff",),
    default_slot: int = 0,
) -> ReferenceRaster:
    """Paint ordered glyph coverage exactly once. Use straight-alpha encoded sRGB source-over."""
    parts = paint_partitions(run, spans, default_slot=default_slot)
    if (
        not isinstance(palette, (list, tuple))
        or not 1 <= len(palette) <= MAX_SLOTS
        or any(part.slot >= len(palette) for part in parts)
    ):
        raise ValueError("Missing or invalid reference paint palette (#RRGGBB)")
    inks = tuple(_ink(color) for color in palette)
    masks = raster_reference_glyphs(run, pixel_em=pixel_em)
    if not masks:
        return ReferenceRaster(0, 0, 1, 1, _png(Image.new("RGBA", (1, 1))))
    left = min(mask.left for mask in masks)
    top = min(mask.top for mask in masks)
    width = max(mask.left + mask.width for mask in masks) - left
    height = max(mask.top + mask.height for mask in masks) - top
    _check_bounds(width, height)
    image = Image.new("RGBA", (width, height))
    part = 0
    for mask in masks:
        while mask.index >= parts[part].stop:
            part += 1
        rgb, alpha = inks[parts[part].slot]
        glyph = Image.new("RGBA", (mask.width, mask.height), rgb)
        with Image.open(io.BytesIO(mask.data)) as decoded:
            coverage = decoded.getchannel("A")
            glyph.putalpha(
                coverage if alpha == 1 else coverage.point([round(i * alpha) for i in range(256)])
            )
        image.alpha_composite(glyph, (mask.left - left, mask.top - top))
    data = _png(image)
    if len(data) > MAX_PNG_BYTES:
        raise ValueError("Reference raster exceeds PNG byte budget")
    return ReferenceRaster(left, top, width, height, data)
