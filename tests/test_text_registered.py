"""Explicit text density retains the fixed reference baseline crop."""

from __future__ import annotations

import io
import math
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont
from pytest import MonkeyPatch

from beatwright.render.typography import (
    GLYPH_SIZE,
    TextRaster,
    _font_bytes,
    registered_text_dimensions,
    text_baseline_geometry,
    text_raster,
    text_raster_registered,
)


def _image(raster: TextRaster) -> Image.Image:
    return Image.open(io.BytesIO(raster.data)).convert("RGBA")


def test_reference_em_is_pixel_identical_to_legacy_raster() -> None:
    for wording in ("Hello", "jg", "(foo)"):
        old = text_raster(Path("."), wording, cache=False)
        registered = text_raster_registered(Path("."), wording, raster_em=256)
        assert registered.geometry() == old.geometry()
        assert _image(registered).tobytes() == _image(old).tobytes()


@pytest.mark.parametrize("raster_em", [512, 1024])
def test_higher_em_keeps_reference_bearing_and_descender(raster_em: int) -> None:
    directory = Path(".")
    wording = "jg"
    reference = text_baseline_geometry(directory, wording)
    registered = text_raster_registered(directory, wording, raster_em=raster_em)
    scale = raster_em / GLYPH_SIZE
    left, top, width, height = registered.capture_bounds
    assert registered.width == round(width * scale)
    assert registered.height == round(height * scale)
    assert left <= reference["left"]
    assert top <= reference["top"]
    assert left + width >= reference["left"] + reference["width"]
    assert top + height >= reference["top"] + reference["height"]
    assert (registered.logical_width, registered.logical_height) == (
        reference["width"],
        reference["height"],
    )
    # Draw an independent RAQM reference with the same selected face and em.
    # Place the glyph directly at the reference baseline on a full canvas.
    font = ImageFont.truetype(
        io.BytesIO(_font_bytes(str(directory.resolve()), None)),
        size=raster_em,
        layout_engine=ImageFont.Layout.RAQM,
    )
    direct = Image.new("RGBA", (registered.width, registered.height))
    ImageDraw.Draw(direct).text(
        (-left * scale, -top * scale),
        wording,
        font=font,
        anchor="ls",
        fill="white",
    )
    actual = _image(registered).getchannel("A")
    expected = direct.getchannel("A")
    assert actual.getbbox() is not None
    assert expected.getbbox() is not None
    for actual_edge, expected_edge in zip(actual.getbbox(), expected.getbbox(), strict=True):
        assert abs(actual_edge - expected_edge) <= 1


def test_long_run_can_downsample_without_changing_reference_geometry() -> None:
    wording = "jg" * 600
    reference = text_baseline_geometry(Path("."), wording)
    raster = text_raster_registered(Path("."), wording, raster_em=8)
    left, top, width, height = raster.capture_bounds
    assert raster.width == round(width / 32)
    assert raster.height == round(height / 32)
    assert left <= reference["left"] and top <= reference["top"]
    assert left + width >= reference["left"] + reference["width"]
    assert (raster.logical_width, raster.logical_height) == (
        reference["width"],
        reference["height"],
    )
    assert raster.width * raster.height <= 4 * 1024 * 1024
    assert _image(raster).getchannel("A").getbbox() is not None


@pytest.mark.parametrize(
    "wording,raster_em",
    [("j", 1), ("jg" * 600, 1), ("jg" * 600, 8), ("j", 128)],
)
def test_low_em_registration_tracks_independent_baseline_anchor(
    wording: str, raster_em: int
) -> None:
    directory = Path(".")
    reference = text_baseline_geometry(directory, wording)
    scale = raster_em / GLYPH_SIZE
    raster = text_raster_registered(directory, wording, raster_em=raster_em)
    left, top, width, height = raster.capture_bounds
    assert raster.width == round(width * scale)
    assert raster.height == round(height * scale)
    if wording == "j":
        assert reference["width"] * scale != math.ceil(reference["width"] * scale)

    font = ImageFont.truetype(
        io.BytesIO(_font_bytes(str(directory.resolve()), None)),
        size=raster_em,
        layout_engine=ImageFont.Layout.RAQM,
    )
    sampled = font.getbbox(wording, anchor="ls")
    measured = registered_text_dimensions(directory, wording, None, raster_em=raster_em)
    assert measured == (
        max(raster.width, sampled[2] - sampled[0] + 4),
        max(raster.height, sampled[3] - sampled[1] + 4),
    )
    direct = Image.new("RGBA", (raster.width, raster.height))
    ImageDraw.Draw(direct).text(
        (-left * scale, -top * scale),
        wording,
        font=font,
        anchor="ls",
        fill="white",
    )
    actual_bbox = _image(raster).getchannel("A").getbbox()
    direct_bbox = direct.getchannel("A").getbbox()
    assert actual_bbox is not None and direct_bbox is not None
    for actual_edge, direct_edge in zip(actual_bbox, direct_bbox, strict=True):
        assert abs(actual_edge - direct_edge) <= 2


def test_terminal_glyph_survives_low_em_capture_union() -> None:
    wording = "z" * 2047 + "|"
    em = 8
    reference = text_baseline_geometry(Path("."), wording)
    raster = text_raster_registered(Path("."), wording, raster_em=em)
    left, top, width, _height = raster.capture_bounds
    font = ImageFont.truetype(
        io.BytesIO(_font_bytes(str(Path(".").resolve()), None)),
        size=em,
        layout_engine=ImageFont.Layout.RAQM,
    )
    sampled = font.getbbox(wording, anchor="ls")
    assert sampled[2] > (reference["left"] + reference["width"]) * em / GLYPH_SIZE
    assert (left + width) * em / GLYPH_SIZE >= sampled[2]
    direct = Image.new("RGBA", (raster.width, raster.height))
    ImageDraw.Draw(direct).text(
        (-left * em / GLYPH_SIZE, -top * em / GLYPH_SIZE),
        wording,
        font=font,
        anchor="ls",
        fill="white",
    )
    assert _image(raster).getchannel("A").getbbox() == direct.getchannel("A").getbbox()
    assert _image(raster).getchannel("A").getbbox()[2] > math.ceil(
        reference["width"] * em / GLYPH_SIZE
    )


def test_explicit_em_and_preallocation_limits(monkeypatch: MonkeyPatch) -> None:
    for value in (True, 0, 3, 4096, 256.0):
        with pytest.raises(ValueError, match="power of two"):
            text_raster_registered(Path("."), "Hello", raster_em=value)

    original_new = Image.new

    def tiny_only(mode: str, size: tuple[int, int], *args: object, **kwargs: object) -> Image.Image:
        if size != (1, 1):
            raise AssertionError("Mask allocated before admission")
        return original_new(mode, size, *args, **kwargs)

    monkeypatch.setattr(Image, "new", tiny_only)
    with pytest.raises(ValueError, match="4 Mi-pixel"):
        text_raster_registered(Path("."), "W" * 2048, raster_em=2048)


@pytest.mark.parametrize("wording,em", [("jg", 8), ("Hello", 256), ("(foo)", 1024)])
def test_registered_producer_already_has_canonical_rgba_encoding(wording: str, em: int) -> None:
    from beatwright.render.images import _png

    raster = text_raster_registered(Path("."), wording, raster_em=em)
    canonical, width, height = _png(raster.data)
    assert canonical == raster.data
    assert (width, height) == (raster.width, raster.height)
