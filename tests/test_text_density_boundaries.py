"""Check density preparation against independently observable run geometry."""

from __future__ import annotations

import json
import math
import sys
from dataclasses import replace
from fractions import Fraction
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw, ImageFont
from PIL.ImageFont import FreeTypeFont
from pytest import MonkeyPatch

from beatwright.author import TextRequest
from beatwright.model import JsonObject
from beatwright.render.text import prepare_text
from beatwright.render.text_density import (
    StretchBound,
    TextRasterTarget,
    TextSampling,
    density_demand,
)
from beatwright.runtime.scene import ImageAsset


def _request(wording: str, size: float = 48, stretch: int = 1) -> TextRequest:
    sampling = TextSampling(TextRasterTarget.canvas(960, 540), StretchBound(stretch))
    return TextRequest(wording, None, None, size, "ltr", None, (), sampling)


def test_finite_logical_size_can_have_zero_raster_demand(tmp_path: Path) -> None:
    request = _request("j", size=1e307, stretch=0)
    result = prepare_text(tmp_path, request, {})
    record = json.loads(result.source_json)
    assert record["raster"]["requested_height"] == 4096
    assert record["density"]["demand"]["desired_em"] == 0
    assert record["raster"]["raster_em"] == 256
    assert all(math.isfinite(n) for n in (result.width, result.height, *result.center))
    assert prepare_text(tmp_path, request, {}, publish=False) == result


def test_subnormal_font_size_preserves_representable_logical_dimensions(tmp_path: Path) -> None:
    size = math.ulp(0.0)
    result = prepare_text(tmp_path, _request("WWW", size=size), {})
    bounds = json.loads(result.source_json)["reference_bounds"]
    assert result.width == float(Fraction(size) * bounds["width"] / 256) > 0
    assert result.height == float(Fraction(size) * bounds["height"] / 256) > 0


def test_unrepresentable_logical_size_rejected_before_raster(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from beatwright.render import typography

    def unexpected_raster(*args: object, **kwargs: object) -> None:
        pytest.fail("Logical geometry must be validated before raster preparation")

    monkeypatch.setattr(typography, "registered_text_dimensions", unexpected_raster)
    with pytest.raises(ValueError, match="logical baseline geometry"):
        prepare_text(tmp_path, replace(_request("WW"), font_size=sys.float_info.max), {})


@pytest.mark.parametrize(
    "canvas,output,size",
    [((1280, 720), (2048, 1152), 160.0), ((65, 65), (66, 66), 252.12121212121212)],
)
def test_rational_video_projection_classifies_exact_bucket_boundary(
    canvas: tuple[int, ...], output: tuple[int, ...], size: float
) -> None:
    target = TextRasterTarget.video(*canvas, *output)
    exact = Fraction(size) * min(Fraction(o, c) for o, c in zip(output, canvas, strict=True))
    result = density_demand(size, StretchBound(), target)
    assert result.bucket_em == (256 if exact <= 256 else 512)
    assert Fraction(result.desired_em) >= exact


def test_downsampled_run_preserves_tall_final_glyph(tmp_path: Path) -> None:
    result = prepare_text(tmp_path, _request("z" * 2047 + "|"), {})
    record = json.loads(result.source_json)
    assert record["raster"]["raster_em"] < 256
    path = tmp_path / ".cache" / "assets" / f"{result.asset.capture_sha256}.png"
    with Image.open(path) as png:
        alpha = png.getchannel("A")
    # The final bar rises above every preceding lowercase z. Small-em rounding
    # accumulates over 2047 advances, so clipping a hinted raster to the fixed
    # reference width can lose the bar even if the overall mask looks complete.
    prefix = alpha.crop((alpha.width - 80, 0, alpha.width - 24, alpha.height)).getbbox()
    suffix = alpha.crop((alpha.width - 24, 0, alpha.width, alpha.height)).getbbox()
    assert prefix is not None and suffix is not None
    assert suffix[1] < prefix[1]


@pytest.mark.parametrize("em", [1 << i for i in range(12)])
def test_registered_alpha_matches_unclipped_baseline_draw_at_every_bucket(
    tmp_path: Path, em: int
) -> None:
    from beatwright.render.typography import text_raster_registered

    text = "j"
    font_data = ImageFont.load_default(size=256).path.getvalue()

    def at(size: int) -> FreeTypeFont:
        return ImageFont.truetype(BytesIO(font_data), size, layout_engine=ImageFont.Layout.RAQM)

    reference = at(256)
    sampled = at(em)
    expected_bounds = tuple(
        op(space(Fraction(v * em, 256)), physical)
        for v, physical, op, space in zip(
            reference.getbbox(text, anchor="ls"),
            sampled.getbbox(text, anchor="ls"),
            (min, min, max, max),
            (math.floor, math.floor, math.ceil, math.ceil),
            strict=True,
        )
    )
    left, top, right, bottom = expected_bounds
    expected = Image.new("L", (right - left, bottom - top))
    ImageDraw.Draw(expected).text((-left, -top), text, font=sampled, fill=255, anchor="ls")
    result = text_raster_registered(tmp_path, text, raster_em=em)
    assert result.sampled_advance == sampled.getlength(text)
    assert result.capture_bounds == tuple(
        n * 256 / em for n in (left, top, expected.width, expected.height)
    )
    with Image.open(BytesIO(result.data)) as actual:
        assert actual.size == expected.size
        assert actual.getchannel("A").tobytes() == expected.tobytes()


def _image_scene(assets: list[ImageAsset]) -> JsonObject:
    from beatwright.author import Canvas, Scene, at_ms
    from beatwright.author import Image as AuthorImage

    images = tuple(
        AuthorImage(f"image_{i}", (at_ms(0), at_ms(10)), 1, 1, asset.source_ref)
        for i, asset in enumerate(assets)
    )
    by_ref = {a.source_ref: a for a in assets}
    return (
        Scene("images", Canvas(960, 540), images).lower(asset_resolver=by_ref.__getitem__).to_dict()
    )


def test_aggregate_images_rejected_before_parent_reproduction(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from beatwright.author import Canvas, Scene, Text, at_ms
    from beatwright.compiler import registry as code_build
    from beatwright.render import images as draw_assets
    from beatwright.render import text as draw_text
    from beatwright.runtime.scene import ImageAsset

    text = Text("t", (at_ms(0), at_ms(10)), text="Hello")
    small = Scene("words", Canvas(960, 540), (text,)).lower(
        raster_target=TextRasterTarget.canvas(960, 540),
        text_resolver=lambda r: prepare_text(tmp_path, r, {}),
    )
    assets = [ImageAsset(f"sha256:{i:064x}", f"{i:064x}", 2048, 2048) for i in range(4)]
    scenes = {"first.py": small.to_dict(), "second.py": _image_scene(assets)}
    response = json.dumps({"errors": {}, "scenes": scenes})

    def worker(*args: object, **kwargs: object) -> SimpleNamespace:
        (tmp_path / "result.json").write_text(response)
        return SimpleNamespace(returncode=0, poll=lambda: 0, wait=lambda: 0)

    def no_raster(*args: object, **kwargs: object) -> None:
        pytest.fail("Parent started image reproduction before checking the whole set")

    monkeypatch.setattr(code_build.subprocess, "Popen", worker)
    monkeypatch.setattr(draw_text, "prepare_text", no_raster)
    monkeypatch.setattr(draw_assets, "capture_image", no_raster)
    inputs = SimpleNamespace(
        root=tmp_path,
        storage=SimpleNamespace(name=tmp_path),
        project_data=lambda: ({}, {"phrases": []}),
        snapshot=SimpleNamespace(
            manifest=lambda: {"entries": [], "versions": {"native_sha256": "0" * 64}}
        ),
        external=[],
        config=SimpleNamespace(entries=[], timeout_seconds=10, python_dependencies=()),
    )
    with pytest.raises(ValueError, match="16 Mi-pixels"):
        code_build.compile_inputs(inputs)


def test_preflight_counts_equal_canonical_pixels_once_across_source_encodings() -> None:
    from beatwright.compiler.registry import _preflight_draw_scenes
    from beatwright.runtime.scene import ImageAsset

    assets = [ImageAsset(f"sha256:{i:064x}", "f" * 64, 2048, 2048) for i in range(5)]
    scene = _image_scene(assets)
    assert _preflight_draw_scenes({"images.py": scene}) == {"images.py": scene}
