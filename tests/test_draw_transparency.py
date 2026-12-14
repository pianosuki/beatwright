"""Transparent capture removes only the preview backdrop, preserving authored paint."""

from __future__ import annotations

import io

import pytest
import resvg_py
from PIL import Image

from beatwright.render.frames import render_draw_frames_svg
from beatwright.targets.osu.canvas import canvas_projection, fit_native_svg
from beatwright.targets.osu.readback import render_loaded_frame


def raster(svg: str) -> Image.Image:
    return Image.open(io.BytesIO(resvg_py.svg_to_bytes(svg_string=svg))).convert("RGBA")


def test_transparency_preserves_authored_preview_color_and_stage_bars() -> None:
    frame = {
        "drawables": [
            {
                "id": "ink",
                "center_x": 63.5,
                "center_y": 64.5,
                "width": 20,
                "height": 20,
                "fill": "#0c1520",
                "opacity": 0.5,
            }
        ]
    }
    projection = canvas_projection({"canvas": {"width": 127, "height": 129}})
    svg = render_draw_frames_svg(127, 129, (frame,), transparent=True)
    actual = raster(fit_native_svg(svg, projection, transparent=True))
    assert actual.getpixel((0, 0)) == (0, 0, 0, 0)
    center = actual.getpixel((480, 270))
    assert center[3] == 128
    assert all(abs(a - b) <= 1 for a, b in zip(center[:3], (12, 21, 32), strict=True))
    assert actual.getpixel((300, 270)) == (0, 0, 0, 0)
    opaque = raster(fit_native_svg(render_draw_frames_svg(127, 129, (frame,)), projection))
    assert opaque.getpixel((0, 0)) == (12, 21, 32, 255)
    assert opaque.getpixel((480, 270)) == (12, 21, 32, 255)


@pytest.mark.parametrize("value", [None, 0, 1, "yes"])
def test_transparency_requires_explicit_boolean(value: int | str | None) -> None:
    with pytest.raises(TypeError, match="transparent"):
        render_draw_frames_svg(960, 540, (), transparent=value)
    with pytest.raises(TypeError, match="transparent"):
        fit_native_svg("<svg></svg>", canvas_projection({}), transparent=value)
    with pytest.raises(TypeError, match="transparent"):
        render_loaded_frame([], {}, 0, transparent=value)


def test_empty_delivery_transparency_preserves_default_backdrop() -> None:
    assert render_loaded_frame([], {}, 0).getpixel((0, 0)) == (12, 21, 32, 255)
    assert render_loaded_frame([], {}, 0, transparent=True).getbbox() is None
