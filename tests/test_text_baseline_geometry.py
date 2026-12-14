"""Baseline text geometry places the shared raster at Pillow's shaped baseline."""

import io
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageDraw, ImageFont

from beatwright.project import init_project
from beatwright.project.assets import import_font
from beatwright.render.typography import GLYPH_SIZE, text_baseline_geometry, text_raster

FONTS = Path(__file__).parent / "fixtures/fonts"
JP = Path(__file__).resolve().parents[1] / "examples/timed-lyrics/font/NotoSansCJKjp-Regular.otf"
DEJAVU = FONTS / "dejavu/DejaVuSans.ttf"


@pytest.mark.parametrize(
    ("text", "font_path", "direction", "language", "outline"),
    [
        ("夜空へ、飛べ！", JP, "ltr", "ja", 0),  # noqa: RUF001
        ("ABC שלום 123", DEJAVU, "rtl", "he", 0),
        ("e\u0301lan", DEJAVU, "ltr", "en", 0.035),
        ("السَّلامُ", DEJAVU, "rtl", "ar", 0.035),
    ],
)
def test_baseline_geometry_places_png_on_explicit_baseline(
    tmp_path: Path, text: str, font_path: Path, direction: str, language: str, outline: float
) -> None:
    project = tmp_path / "project"
    init_project(project, "Baseline geometry")
    ref = import_font(project, 0, "face", font_path)["font"]["ref"]
    geometry = text_baseline_geometry(
        project, text, ref, outline, direction=direction, language=language
    )
    raster = text_raster(project, text, ref, outline, direction=direction, language=language)
    assert (geometry["width"], geometry["height"]) == (raster.width, raster.height)
    assert (raster.logical_width, raster.logical_height) == (raster.width, raster.height)

    font = ImageFont.truetype(str(font_path), size=GLYPH_SIZE, layout_engine=ImageFont.Layout.RAQM)
    shaping = {"direction": direction, "language": language}
    stroke = max(1, round(GLYPH_SIZE * outline)) if outline else 0
    expected_bounds = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox(
        (0, 0), text, font=font, anchor="ls", stroke_width=stroke, **shaping
    )
    assert (geometry["left"], geometry["top"]) == expected_bounds[:2]
    assert (geometry["width"], geometry["height"]) == (
        expected_bounds[2] - expected_bounds[0],
        expected_bounds[3] - expected_bounds[1],
    )
    assert geometry["advance"] == font.getlength(text, **shaping)

    baseline = (256, 512)
    size = (2048, 1024)
    expected = Image.new("L", size)
    if stroke:
        face = Image.new("L", size)
        edge = Image.new("L", size)
        ImageDraw.Draw(face).text(baseline, text, font=font, anchor="ls", fill=255, **shaping)
        ImageDraw.Draw(edge).text(
            baseline,
            text,
            font=font,
            anchor="ls",
            fill=255,
            stroke_width=stroke,
            stroke_fill=255,
            **shaping,
        )
        expected = ImageChops.subtract(edge, face)
    else:
        ImageDraw.Draw(expected).text(baseline, text, font=font, anchor="ls", fill=255, **shaping)
    actual = Image.new("L", size)
    png_alpha = Image.open(io.BytesIO(raster.data)).getchannel("A")
    actual.paste(png_alpha, (baseline[0] + geometry["left"], baseline[1] + geometry["top"]))
    assert ImageChops.difference(actual, expected).getbbox() is None


def test_baseline_geometry_uses_complete_run_fallback_and_rejects_multiline(tmp_path: Path) -> None:
    project = tmp_path / "project"
    init_project(project, "Baseline fallback")
    ref = import_font(project, 0, "japanese", JP)["font"]["ref"]
    fallback = text_baseline_geometry(project, "夜空", fallback_fonts=(ref,), language="ja")
    selected = text_baseline_geometry(project, "夜空", ref, language="ja")
    assert fallback == selected
    with pytest.raises(ValueError, match="single-line"):
        text_baseline_geometry(project, "夜\n空", ref, language="ja")
