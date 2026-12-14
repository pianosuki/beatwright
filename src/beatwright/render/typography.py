"""One deterministic glyph mask shared by native preview and delivery adapters."""

from __future__ import annotations

import hashlib
import io
import math
import os
import re
import tempfile
import unicodedata
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Self, cast

import uharfbuzz as hb
from PIL import Image, ImageChops, ImageDraw, ImageFont, __version__, features

from beatwright.model import JsonObject
from beatwright.model.paint import MAX_MASK_HEIGHT as MAX_MASK_HEIGHT
from beatwright.model.paint import MAX_MASK_PIXELS as MAX_MASK_PIXELS
from beatwright.model.paint import MAX_MASK_WIDTH as MAX_MASK_WIDTH
from beatwright.model.typography import _TextOptions as _TextOptions
from beatwright.model.typography import text_options as text_options
from beatwright.project.assets import font_path
from beatwright.render.images import MAX_PNG_PIXELS

type _Box = tuple[float, float, float, float]


class _MaskShaping(_TextOptions):
    """Shaping options plus the fixed line spacing of a mask draw."""

    spacing: float


type _RegisteredMeasure = tuple[
    ImageFont.FreeTypeFont,
    JsonObject,
    _Box,
    tuple[int, int],
    tuple[int, int],
    tuple[int, int],
    int,
    _TextOptions,
    tuple[int, int],
    _Box,
    float,
]

GLYPH_SIZE = 256
MAX_GLYPH_SIZE = 2048
_REGISTERED_PADDING = 2
type _FontKey = tuple[str, str | None]
_coverage_scope: ContextVar[set[_FontKey] | None] = ContextVar("font_coverage_scope", default=None)
_font_data_scope: ContextVar[OrderedDict[_FontKey, bytes] | None] = ContextVar(
    "font_data_scope", default=None
)


@contextmanager
def font_selection_scope() -> Iterator[None]:
    """Verify each font once within one isolated compilation, without cross-request trust."""
    token = _coverage_scope.set(set())
    data_token = _font_data_scope.set(OrderedDict())
    try:
        yield
    finally:
        _font_data_scope.reset(data_token)
        _coverage_scope.reset(token)


@lru_cache(maxsize=1)
def renderer_signature() -> JsonObject:
    """Invalidate delivery caches when shaping, rasterization, or default font changes."""
    return {
        "pillow": __version__,
        "font_selection": {"harfbuzz": hb.version_string(), "policy": 1},
        "glyph_masks": {"policy": 2, "layout_em": GLYPH_SIZE, "max_em": MAX_GLYPH_SIZE},
        "libraries": {
            name: features.version(name)
            for name in ("raqm", "freetype2", "harfbuzz", "fribidi", "zlib")
        },
        "builtin_font": hashlib.sha256(_font_bytes("", None)).hexdigest(),
    }


def _font_bytes(directory: str, font_ref: str | None) -> bytes:
    scope = _font_data_scope.get()
    if scope is None:
        return _unscoped_font_bytes(directory, font_ref)
    key = (directory, font_ref)
    if key not in scope:
        scope[key] = _load_font_bytes(directory, font_ref)
        if len(scope) > 32:
            scope.popitem(last=False)
    else:
        scope.move_to_end(key)
    return scope[key]


@lru_cache(maxsize=32)
def _unscoped_font_bytes(directory: str, font_ref: str | None) -> bytes:
    return _load_font_bytes(directory, font_ref)


def _load_font_bytes(directory: str, font_ref: str | None) -> bytes:
    if font_ref is None:
        default = ImageFont.load_default(size=GLYPH_SIZE)
        if not isinstance(default, ImageFont.FreeTypeFont) or not isinstance(
            default.path, io.BytesIO
        ):
            raise ValueError("Built-in font requires Pillow built with FreeType")
        return default.path.getvalue()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", font_ref):
        raise ValueError("Invalid font reference")
    path = font_path(Path(directory), font_ref[7:])
    with path.open("rb") as handle:
        data = handle.read(16 * 1024 * 1024 + 1)
    if len(data) > 16 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != font_ref[7:]:
        raise ValueError("Imported font bytes differ from their content reference")
    return data


def layout_direction(text: str, direction: str = "auto") -> str:
    """Resolve automatic direction from the first strong bidi character."""
    text_options(direction)
    if direction != "auto":
        return direction
    for char in text:
        bidi = unicodedata.bidirectional(char)
        if bidi in {"R", "AL"}:
            return "rtl"
        if bidi == "L":
            return "ltr"
    return "ltr"


@lru_cache(maxsize=8)
def _coverage_font(data: bytes) -> hb.Font:
    return hb.Font(hb.Face(data))


def font_coverage(directory: Path, text: str, font_ref: str | None = None) -> JsonObject:
    """Report which requested characters the selected font can draw."""
    if not isinstance(text, str) or len(text) > 2048:
        raise ValueError("Text elements must contain at most 2048 characters")
    if font_ref is not None and (
        not isinstance(font_ref, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", font_ref)
    ):
        raise ValueError("Invalid font reference")
    key = (str(directory.resolve()), font_ref)
    snapshot = _coverage_scope.get()
    # Each compilation verifies font bytes before caching them. Outside compilation,
    # verify them on every request, including process cache hits.
    if font_ref is not None and _font_data_scope.get() is None:
        font_path(directory, font_ref[7:])
    font = _coverage_font(_font_bytes(*key))
    if snapshot is not None:
        snapshot.add(key)
    chars = dict.fromkeys(unicodedata.normalize("NFC", text))
    missing = [
        char
        for char in chars
        if char not in "\n\r"
        and unicodedata.category(char) != "Cf"
        and not (0xFE00 <= ord(char) <= 0xFE0F or 0xE0100 <= ord(char) <= 0xE01EF)
        and not font.get_nominal_glyph(ord(char))
    ]
    return {
        "font_ref": font_ref,
        "covers_text": not missing,
        "missing": [f"U+{ord(char):04X}" for char in missing],
    }


def select_text_font(
    directory: Path,
    text: str,
    font_ref: str | None = None,
    *,
    direction: str = "auto",
    language: str | None = None,
    fallback_fonts: Sequence[str] = (),
) -> JsonObject:
    """Report font coverage and the first usable fallback."""
    text_options(direction, language, fallback_fonts)
    if font_ref is not None and (
        not isinstance(font_ref, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", font_ref)
    ):
        raise ValueError("Invalid font reference")
    candidates = list(dict.fromkeys((font_ref, *fallback_fonts)))
    reports = [font_coverage(directory, text, ref) for ref in candidates]
    selected = next((report for report in reports if report["covers_text"]), None)
    return {
        "supported": selected is not None,
        "font_ref": selected["font_ref"] if selected else None,
        "fallback_used": bool(selected and selected is not reports[0]),
        "fonts": reports,
    }


def _selected_font(
    directory: Path,
    text: str,
    font_ref: str | None,
    direction: str,
    language: str | None,
    fallback_fonts: Sequence[str],
) -> str:
    selected = select_text_font(
        directory,
        text,
        font_ref,
        direction=direction,
        language=language,
        fallback_fonts=fallback_fonts,
    )
    if not selected["supported"]:
        missing = selected["fonts"][0]["missing"]
        detail = ", ".join(missing[:8]) + (" and more" if len(missing) > 8 else "")
        raise ValueError(
            f"No chosen font covers this complete text ({detail}). Import a suitable font or add it to the fallback list."
        )
    return cast("str", selected["font_ref"])


@dataclass(frozen=True)
class TextRaster:
    """Encoded text coverage with raster and logical dimensions."""

    data: bytes
    width: int
    height: int
    logical_width: int
    logical_height: int
    raster_em: int
    capture_bounds: tuple[float, float, float, float] | None = None
    sampled_advance: float | None = None

    def geometry(self: Self) -> JsonObject:
        """Report dimensions and density alongside the encoded text mask."""
        return {
            "width": self.width,
            "height": self.height,
            "logical_width": self.logical_width,
            "logical_height": self.logical_height,
            "raster_em": self.raster_em,
        }


@lru_cache(maxsize=512)
def _bounds(
    directory: str,
    font_ref: str,
    text: str,
    outline: int,
    direction: str,
    language: str,
    size: int = GLYPH_SIZE,
) -> _Box:
    if not features.check("raqm"):
        raise RuntimeError("Text rendering requires Pillow with RAQM shaping support")
    font = ImageFont.truetype(
        io.BytesIO(_font_bytes(directory, font_ref)),
        size=size,
        layout_engine=ImageFont.Layout.RAQM,
    )
    stroke = max(1, round(size * outline)) if outline else 0
    bounds = ImageDraw.Draw(Image.new("L", (1, 1))).multiline_textbbox(
        (0, 0),
        text,
        font=font,
        stroke_width=stroke,
        spacing=4 * size / GLYPH_SIZE,
        **text_options(direction, language),
    )
    return bounds


def _dimensions(bounds: _Box) -> tuple[int, int]:
    return max(1, math.ceil(bounds[2] - bounds[0])), max(1, math.ceil(bounds[3] - bounds[1]))


def _fits(width: int, height: int) -> bool:
    return (
        width <= MAX_MASK_WIDTH and height <= MAX_MASK_HEIGHT and width * height <= MAX_MASK_PIXELS
    )


def text_pixel_height(
    element: JsonObject, parents: Mapping[str, JsonObject] | None = None, pixel_scale: float = 1
) -> int:
    """One bounded preparation bucket for the complete authored scale animation."""

    def maximum_scale(item: JsonObject) -> float:
        track = item.get("tracks", {}).get("scale", [])
        if track:
            return float(max(abs(k["value"]) for k in track))
        return float(abs(item.get("scale", 1)))

    height = element["height"] * maximum_scale(element) * pixel_scale
    parent = element.get("parent")
    seen: set[str] = set()
    while parents is not None and parent:
        if parent in seen:
            raise ValueError("Cyclic text parent graph")
        seen.add(parent)
        item = parents[parent]
        height *= maximum_scale(item)
        parent = item.get("parent")
    if not math.isfinite(height):
        return MAX_MASK_HEIGHT
    return min(MAX_MASK_HEIGHT, 1 << math.ceil(math.log2(max(1.0, height))))


@lru_cache(maxsize=256)
def _mask(
    directory: str,
    font_ref: str | None,
    text: str,
    outline: float = 0,
    direction: str = "auto",
    language: str | None = None,
    raster_em: int = GLYPH_SIZE,
) -> TextRaster:
    font = ImageFont.truetype(
        io.BytesIO(_font_bytes(directory, font_ref)),
        size=raster_em,
        layout_engine=ImageFont.Layout.RAQM,
    )
    stroke = max(1, round(raster_em * outline)) if outline else 0
    options = text_options(direction, language)
    shaping = _MaskShaping(
        direction=options["direction"],
        language=options["language"],
        spacing=4 * raster_em / GLYPH_SIZE,
    )
    bounds = _bounds(directory, font_ref, text, outline, direction, language, raster_em)
    width, height = _dimensions(bounds)
    logical_width, logical_height = _dimensions(
        _bounds(directory, font_ref, text, outline, direction, language)
    )
    if not _fits(width, height):
        raise ValueError("Text mask is too large. Split it into shorter text elements")
    if not text.strip():
        width = height = logical_width = logical_height = 1
    image = Image.new("RGBA", (width, height))
    position = (-bounds[0], -bounds[1])
    if stroke:
        face = Image.new("L", (width, height))
        edge = Image.new("L", (width, height))
        ImageDraw.Draw(face).multiline_text(position, text, font=font, fill=255, **shaping)
        ImageDraw.Draw(edge).multiline_text(
            position, text, font=font, fill=255, stroke_width=stroke, stroke_fill=255, **shaping
        )
        image.paste("white", (0, 0, width, height))
        image.putalpha(ImageChops.subtract(edge, face))
    else:
        ImageDraw.Draw(image).multiline_text(position, text, font=font, fill="white", **shaping)
    output = io.BytesIO()
    image.save(output, format="PNG", compress_level=9)
    return TextRaster(output.getvalue(), width, height, logical_width, logical_height, raster_em)


def text_raster(
    directory: Path,
    text: str,
    font_ref: str | None = None,
    outline: float = 0,
    *,
    direction: str = "auto",
    language: str | None = None,
    fallback_fonts: Sequence[str] = (),
    pixel_height: int | None = None,
    cache: bool = True,
    admit_pixels: Callable[[int], None] | None = None,
) -> TextRaster:
    """Rasterize centered glyph bounds at the visible stage height set by the element."""
    if type(outline) not in (int, float) or not math.isfinite(outline) or not 0 <= outline <= 0.1:
        raise ValueError("Text outline must be in 0..0.1 em")
    font_ref = _selected_font(directory, text, font_ref, direction, language, fallback_fonts)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if pixel_height is not None and (
        type(pixel_height) is not int or not 1 <= pixel_height <= MAX_MASK_HEIGHT
    ):
        raise ValueError("Text pixel height must be an integer in 1..4096")
    key = (str(directory.resolve()), font_ref, text, outline, direction, language)
    _, logical_height = _dimensions(_bounds(*key))
    raster_em = GLYPH_SIZE
    while (
        pixel_height is not None
        and raster_em < MAX_GLYPH_SIZE
        and logical_height * raster_em / GLYPH_SIZE < pixel_height
    ):
        raster_em *= 2
    while not _fits(*_dimensions(_bounds(*key, raster_em))) and raster_em > 1:
        raster_em //= 2
    if admit_pixels is not None:
        width, height = _dimensions(_bounds(*key, raster_em))
        if _fits(width, height):
            admit_pixels(width * height)
    raster = _mask if cache else _mask.__wrapped__
    return raster(*key, raster_em)


def _registered_measure(
    directory: Path,
    text: str,
    font_ref: str | None,
    outline: float,
    direction: str,
    language: str | None,
    fallback_fonts: Sequence[str],
    raster_em: int,
) -> _RegisteredMeasure:
    if (
        type(raster_em) is not int
        or not 1 <= raster_em <= MAX_GLYPH_SIZE
        or raster_em & (raster_em - 1)
    ):
        raise ValueError("Text raster_em must be a power of two in 1..2048")
    if type(outline) not in (int, float) or not math.isfinite(outline) or not 0 <= outline <= 0.1:
        raise ValueError("Text outline must be in 0..0.1 em")
    if not features.check("raqm"):
        raise RuntimeError("Text rendering requires Pillow with RAQM shaping support")
    selected = _selected_font(directory, text, font_ref, direction, language, fallback_fonts)
    reference = text_baseline_geometry(
        directory,
        text,
        selected,
        outline,
        direction=direction,
        language=language,
    )
    font = ImageFont.truetype(
        io.BytesIO(_font_bytes(str(directory.resolve()), selected)),
        size=raster_em,
        layout_engine=ImageFont.Layout.RAQM,
    )
    stroke = max(1, round(raster_em * outline)) if outline else 0
    shaping = text_options(direction, language)
    sampled = font.getbbox(text, anchor="ls", stroke_width=stroke, **shaping)
    source_width, source_height = _dimensions(sampled)
    scale = raster_em / GLYPH_SIZE
    left_px = math.floor(min(reference["left"] * scale, sampled[0]))
    top_px = math.floor(min(reference["top"] * scale, sampled[1]))
    right_px = math.ceil(max((reference["left"] + reference["width"]) * scale, sampled[2]))
    bottom_px = math.ceil(max((reference["top"] + reference["height"]) * scale, sampled[3]))
    target_width, target_height = right_px - left_px, bottom_px - top_px
    capture_bounds = (
        left_px / scale,
        top_px / scale,
        target_width / scale,
        target_height / scale,
    )
    sampled_advance = font.getlength(text, **shaping)
    padding = _REGISTERED_PADDING
    padded_width, padded_height = source_width + 2 * padding, source_height + 2 * padding
    return (
        font,
        reference,
        sampled,
        (source_width, source_height),
        (target_width, target_height),
        (padded_width, padded_height),
        stroke,
        shaping,
        (left_px, top_px),
        capture_bounds,
        sampled_advance,
    )


def registered_text_dimensions(
    directory: Path,
    text: str,
    font_ref: str | None,
    *,
    outline: float = 0,
    raster_em: int,
    direction: str = "auto",
    language: str | None = None,
) -> tuple[int, int]:
    """Measure the largest temporary or output crop without raster allocation."""
    _, _, _, _, target, padded, _, _, _, _, _ = _registered_measure(
        directory, text, font_ref, outline, direction, language, (), raster_em
    )
    return max(target[0], padded[0]), max(target[1], padded[1])


def text_raster_em(
    directory: Path,
    text: str,
    font_ref: str | None = None,
    raster_em: int = 256,
    *,
    outline: float = 0,
    direction: str = "auto",
    language: str | None = None,
    fallback_fonts: Sequence[str] = (),
    cache: bool = True,
) -> TextRaster:
    """Rasterize at an explicit em for authored-resolution delivery."""
    if type(raster_em) is not int or not 1 <= raster_em <= MAX_GLYPH_SIZE:
        raise ValueError("Text raster_em must be an integer in 1..2048")
    if type(outline) not in (int, float) or not math.isfinite(outline) or not 0 <= outline <= 0.1:
        raise ValueError("Text outline must be in 0..0.1 em")
    font_ref = _selected_font(directory, text, font_ref, direction, language, fallback_fonts)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    key = (str(directory.resolve()), font_ref, text, outline, direction, language)
    if not _fits(*_dimensions(_bounds(*key, raster_em))):
        raise ValueError("Text mask is too large. Split it into shorter text elements")
    raster = _mask if cache else _mask.__wrapped__
    return raster(*key, raster_em)


def text_raster_registered(
    directory: Path,
    text: str,
    font_ref: str | None = None,
    outline: float = 0,
    *,
    direction: str = "auto",
    language: str | None = None,
    fallback_fonts: Sequence[str] = (),
    raster_em: int = GLYPH_SIZE,
) -> TextRaster:
    """Rasterize at an explicit em into the fixed 256-em baseline crop."""
    (
        font,
        reference,
        sampled,
        source_size,
        target,
        padded,
        stroke,
        shaping,
        capture_pixel_origin,
        capture_bounds,
        sampled_advance,
    ) = _registered_measure(
        directory, text, font_ref, outline, direction, language, fallback_fonts, raster_em
    )
    source_width, source_height = source_size
    target_width, target_height = target
    padded_width, padded_height = padded
    padding = _REGISTERED_PADDING
    for width, height in (
        (source_width, source_height),
        (target_width, target_height),
        (padded_width, padded_height),
    ):
        if width > MAX_MASK_WIDTH or height > MAX_MASK_HEIGHT or width * height > MAX_PNG_PIXELS:
            raise ValueError(
                "Text exceeds the shared-engine 4 Mi-pixel image limit. To fit the limit, split the phrase"
            )
    source = Image.new("RGBA", (padded_width, padded_height))
    position = (padding - sampled[0], padding - sampled[1])
    if stroke:
        face = Image.new("L", source.size)
        edge = Image.new("L", source.size)
        ImageDraw.Draw(face).text(position, text, font=font, anchor="ls", fill=255, **shaping)
        ImageDraw.Draw(edge).text(
            position,
            text,
            font=font,
            anchor="ls",
            fill=255,
            stroke_width=stroke,
            stroke_fill=255,
            **shaping,
        )
        source.paste("white", (0, 0, padded_width, padded_height))
        source.putalpha(ImageChops.subtract(edge, face))
    else:
        ImageDraw.Draw(source).text(position, text, font=font, anchor="ls", fill="white", **shaping)
    # The capture crop encloses both reference and sampled bounds on the em
    # pixel grid. The inverse affine is a pure translation, so hinting cannot
    # stretch a glyph or crop a terminal glyph beyond the reference bounds.
    offset_x = capture_pixel_origin[0] - sampled[0] + padding
    offset_y = capture_pixel_origin[1] - sampled[1] + padding
    image = source.transform(
        (target_width, target_height),
        Image.Transform.AFFINE,
        (1, 0, offset_x, 0, 1, offset_y),
        resample=Image.Resampling.BICUBIC,
    )
    output = io.BytesIO()
    image.save(output, format="PNG", compress_level=9)
    return TextRaster(
        output.getvalue(),
        target_width,
        target_height,
        reference["width"],
        reference["height"],
        raster_em,
        capture_bounds,
        sampled_advance,
    )


def text_pixels(
    directory: Path,
    text: str,
    font_ref: str | None = None,
    outline: float = 0,
    *,
    direction: str = "auto",
    language: str | None = None,
    fallback_fonts: Sequence[str] = (),
    pixel_height: int | None = None,
    cache: bool = True,
) -> tuple[bytes, int, int]:
    """PNG bytes and physical dimensions, including for read-only transient callers."""
    raster = text_raster(
        directory,
        text,
        font_ref,
        outline,
        direction=direction,
        language=language,
        fallback_fonts=fallback_fonts,
        pixel_height=pixel_height,
        cache=cache,
    )
    return raster.data, raster.width, raster.height


def text_geometry(
    directory: Path,
    text: str,
    font_ref: str | None = None,
    outline: float = 0,
    *,
    direction: str = "auto",
    language: str | None = None,
    fallback_fonts: Sequence[str] = (),
) -> dict[str, int]:
    """Reference bounds without allocating an image or limiting fitted line length."""
    if type(outline) not in (int, float) or not math.isfinite(outline) or not 0 <= outline <= 0.1:
        raise ValueError("Text outline must be in 0..0.1 em")
    font_ref = _selected_font(directory, text, font_ref, direction, language, fallback_fonts)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    width, height = _dimensions(
        _bounds(str(directory.resolve()), font_ref, text, outline, direction, language)
    )
    return {"width": width if text.strip() else 1, "height": height if text.strip() else 1}


def text_baseline_geometry(
    directory: Path,
    text: str,
    font_ref: str | None = None,
    outline: float = 0,
    *,
    direction: str = "auto",
    language: str | None = None,
    fallback_fonts: Sequence[str] = (),
) -> JsonObject:
    """Single-line raster bounds and advance in reference pixels from a left baseline."""
    if not text.strip() or "\n" in text or "\r" in text:
        raise ValueError("Baseline text needs nonempty single-line text")
    if len(text) > 2048:
        raise ValueError("Text elements must contain at most 2048 characters")
    if type(outline) not in (int, float) or not math.isfinite(outline) or not 0 <= outline <= 0.1:
        raise ValueError("Text outline must be in 0..0.1 em")
    font_ref = _selected_font(directory, text, font_ref, direction, language, fallback_fonts)
    key = (str(directory.resolve()), font_ref, text, outline, direction, language)
    left, top, right, bottom = _bounds(*key)
    font = ImageFont.truetype(
        io.BytesIO(_font_bytes(key[0], font_ref)),
        size=GLYPH_SIZE,
        layout_engine=ImageFont.Layout.RAQM,
    )
    return {
        "left": left,
        "top": top - font.getmetrics()[0],
        "width": max(1, math.ceil(right - left)),
        "height": max(1, math.ceil(bottom - top)),
        "advance": font.getlength(text, **text_options(direction, language)),
    }


def text_mask(
    directory: Path,
    text: str,
    font_ref: str | None = None,
    outline: float = 0,
    *,
    direction: str = "auto",
    language: str | None = None,
    fallback_fonts: Sequence[str] = (),
    pixel_height: int | None = None,
) -> JsonObject:
    """Render text coverage and store the PNG by digest."""
    raster = text_raster(
        directory,
        text,
        font_ref,
        outline,
        direction=direction,
        language=language,
        fallback_fonts=fallback_fonts,
        pixel_height=pixel_height,
    )
    data = raster.data
    digest = hashlib.sha256(data).hexdigest()
    path = directory / ".cache" / "assets" / f"{digest}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
            temporary.write(data)
            staged = Path(temporary.name)
        try:
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)
    return {
        "ref": f"sha256:{digest}",
        "hash": digest,
        **raster.geometry(),
        "path": str(path),
    }


def text_metrics(
    directory: Path,
    text: str,
    font_ref: str | None = None,
    outline: float = 0,
    *,
    direction: str = "auto",
    language: str | None = None,
    fallback_fonts: Sequence[str] = (),
) -> JsonObject:
    """Single-line glyph bounds and advance, measured from the baseline in em units."""
    if not text.strip() or "\n" in text or "\r" in text:
        raise ValueError("Layout words need nonempty single-line text")
    if len(text) > 2048:
        raise ValueError("Text elements must contain at most 2048 characters")
    if type(outline) not in (int, float) or not math.isfinite(outline) or not 0 <= outline <= 0.1:
        raise ValueError("Text outline must be in 0..0.1 em")
    if not features.check("raqm"):
        raise RuntimeError("Text rendering requires Pillow with RAQM shaping support")
    font_ref = _selected_font(directory, text, font_ref, direction, language, fallback_fonts)
    measured = _metrics(str(directory.resolve()), text, font_ref, outline, direction, language)
    return dict(zip(("left", "top", "width", "height", "advance"), measured, strict=True))


@lru_cache(maxsize=512)
def _metrics(
    directory: str,
    text: str,
    font_ref: str | None,
    outline: float,
    direction: str,
    language: str | None,
) -> tuple[float, float, float, float, float]:
    """Cache immutable measurements after the caller verifies font coverage and bytes."""
    font = ImageFont.truetype(
        io.BytesIO(_font_bytes(directory, font_ref)),
        size=GLYPH_SIZE,
        layout_engine=ImageFont.Layout.RAQM,
    )
    stroke = max(1, round(GLYPH_SIZE * outline)) if outline else 0
    shaping = text_options(direction, language)
    left, top, right, bottom = font.getbbox(text, anchor="ls", stroke_width=stroke, **shaping)
    width, height = max(1, right - left), max(1, bottom - top)
    return (
        left / GLYPH_SIZE,
        top / GLYPH_SIZE,
        width / GLYPH_SIZE,
        height / GLYPH_SIZE,
        font.getlength(text, **shaping) / GLYPH_SIZE,
    )
