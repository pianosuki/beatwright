"""Intrinsic SVG images preserve captured texels across shared consumers."""

from __future__ import annotations

import hashlib
import io
import random
from pathlib import Path

import pytest
import resvg_py
from PIL import Image

from beatwright.model import JsonObject
from beatwright.model.text_runs import GlyphContribution, TextRun
from beatwright.render.composition_svg import EmbeddedImages, append_composition_frame_svg
from beatwright.render.frames import render_draw_frames_svg
from beatwright.runtime.scene import ImageAsset


def asset(
    tmp_path: Path, width: int, height: int, *, mask: bool = False
) -> tuple[Image.Image, JsonObject]:
    rng = random.Random(width * 31 + height)
    image = Image.new("RGBA", (width, height))
    if mask:
        image.putdata(
            [
                (255, 255, 255, 255 if (x + y) % 2 else 0)
                for y in range(height)
                for x in range(width)
            ]
        )
    else:
        image.putdata(
            [
                (rng.randrange(256), 255 * ((x + y) % 2), rng.randrange(256), 255)
                for y in range(height)
                for x in range(width)
            ]
        )
    data = io.BytesIO()
    image.save(data, format="PNG")
    encoded = data.getvalue()
    digest = hashlib.sha256(encoded).hexdigest()
    storage = tmp_path / ".cache" / "assets"
    storage.mkdir(parents=True, exist_ok=True)
    (storage / f"{digest}.png").write_bytes(encoded)
    desc = {
        "source_ref": f"sha256:{digest}",
        "capture_sha256": digest,
        "pixel_width": width,
        "pixel_height": height,
    }
    return image, desc


def matrix(x: float, y: float) -> JsonObject:
    return {"a": 1.0, "b": 0.0, "c": 0.0, "d": 1.0, "tx": x, "ty": y}


def color(rgb: tuple[int, int, int] = (255, 255, 255)) -> JsonObject:
    return dict(zip(("r", "g", "b"), (x / 255 for x in rgb), strict=True)) | {
        "a": 1.0,
        "space": "encoded_srgb",
    }


def row(
    desc: JsonObject, x: float, y: float, tint: tuple[int, int, int] = (255, 255, 255)
) -> JsonObject:
    return {
        "id": "image",
        "kind": "image",
        "width": desc["pixel_width"],
        "height": desc["pixel_height"],
        "map": matrix(x, y),
        "opacity": 1.0,
        "color": color(tint),
        "asset": desc,
        "source_path": ["image"],
        "source_space": "image",
        "destination_space": "canvas",
    }


def frame(*rows: JsonObject, passes: list[JsonObject] | tuple[()] = ()) -> JsonObject:
    return {
        "composition_profile": "encoded_srgb_source_over_v1",
        "drawables": list(rows),
        "passes": list(passes),
    }


def raster(svg: str) -> Image.Image:
    return Image.open(
        io.BytesIO(resvg_py.svg_to_bytes(svg_string=svg, skip_system_fonts=True))
    ).convert("RGBA")


def compose(
    tmp_path: Path, rows: list[JsonObject], passes: list[JsonObject] | tuple[()] = ()
) -> tuple[str, EmbeddedImages]:
    chunks = ['<svg xmlns="http://www.w3.org/2000/svg" width="96" height="64">']
    images = EmbeddedImages(tmp_path, chunks)
    append_composition_frame_svg(
        chunks, frame(*rows, passes=passes), 96, 64, images=images, frame_index=0
    )
    chunks.append("</svg>")
    return "".join(chunks), images


@pytest.mark.parametrize("size", [(61, 19), (7, 3), (1, 19), (19, 1), (17, 15)])
@pytest.mark.parametrize("tint", [(255, 255, 255), (93, 128, 161)])
def test_opaque_texels_at_integer_stage_positions(
    tmp_path: Path, size: tuple[int, ...], tint: tuple[int, ...]
) -> None:
    source, desc = asset(tmp_path, *size)
    left, top = 12, 13
    svg, _ = compose(tmp_path, [row(desc, left + size[0] / 2, top + size[1] / 2, tint)])
    output = raster(svg)
    for y in range(64):
        for x in range(96):
            actual = output.getpixel((x, y))
            if left <= x < left + size[0] and top <= y < top + size[1]:
                pixel = source.getpixel((x - left, y - top))
                expected = tuple((pixel[c] * tint[c] + 127) // 255 for c in range(3))
                assert actual[3] == 255
                assert all(
                    abs(actual[c] - expected[c]) <= (0 if tint == (255, 255, 255) else 1)
                    for c in range(3)
                )
            else:
                assert actual == (0, 0, 0, 0)


def test_shared_references_and_conflicting_dimensions(tmp_path: Path) -> None:
    _, desc = asset(tmp_path, 7, 3)
    svg, images = compose(tmp_path, [row(desc, 10.5, 10.5), row(desc, 30.5, 10.5, (93, 128, 161))])
    assert svg.count('href="data:image/png;base64,') == 1
    assert svg.count('href="#composition-image-0"') == 2
    assert (
        images.total_bytes
        == (tmp_path / ".cache" / "assets" / f"{desc['capture_sha256']}.png").stat().st_size
    )
    with pytest.raises(ValueError, match="Conflicting captured image dimensions"):
        images.reference(desc | {"pixel_width": 8})


def test_mixed_legacy_and_transparent_standalone(tmp_path: Path) -> None:
    source, desc = asset(tmp_path, 7, 3)
    legacy = row(desc, 12.5, 10.5)
    legacy.pop("color")
    standalone = render_draw_frames_svg(
        48, 32, [{"drawables": [legacy]}], directory=tmp_path, transparent=True
    )
    mixed = render_draw_frames_svg(
        48, 32, [frame(), {"drawables": [legacy]}], directory=tmp_path, transparent=True
    )
    for svg in (standalone, mixed):
        result = raster(svg)
        assert result.crop((9, 9, 16, 12)).tobytes() == source.tobytes()
        assert result.getpixel((8, 9)) == (0, 0, 0, 0)
    assert mixed.count('href="data:image/png;base64,') == 1
    opaque = render_draw_frames_svg(48, 32, [{"drawables": [legacy]}], directory=tmp_path)
    assert "<use " not in opaque and opaque.count("<image ") == 1
    expected = Image.new("RGBA", (48, 32), "#0c1520")
    expected.paste(source, (9, 9))
    assert raster(opaque).tobytes() == expected.tobytes()


def test_glyph_mask_uses_intrinsic_size_and_bearings(tmp_path: Path) -> None:
    source, desc = asset(tmp_path, 7, 3, mask=True)
    image_asset = ImageAsset(**desc)
    run = TextRun("b" * 64, 16, 16, 1, (0,), (image_asset,), (GlyphContribution(0, 0, -2, 3, 0),))
    text = {
        "kind": "text",
        "map": matrix(20, 20),
        "opacity": 1.0,
        "text_run": run.to_dict(),
        "paints": [color((255, 0, 0))],
    }
    svg, _ = compose(tmp_path, [text])
    result = raster(svg)
    for y in range(3):
        for x in range(7):
            assert result.getpixel((18 + x, 23 + y)) == (
                (255, 0, 0, 255) if source.getpixel((x, y))[3] else (0, 0, 0, 0)
            )
    assert result.getpixel((17, 23)) == (0, 0, 0, 0)


def test_fixed_pass_clip_applies_to_intrinsic_image(tmp_path: Path) -> None:
    source, desc = asset(tmp_path, 7, 3)
    clip = {
        "id": "clip",
        "parent_id": None,
        "first": 0,
        "end": 1,
        "opacity": 1.0,
        "bounds": {"x": 11, "y": 10, "width": 3, "height": 2},
    }
    svg, _ = compose(tmp_path, [row(desc, 12.5, 10.5)], [clip])
    output = raster(svg)
    for y in range(9, 12):
        for x in range(9, 16):
            assert output.getpixel((x, y)) == (
                source.getpixel((x - 9, y - 9)) if 11 <= x < 14 and 10 <= y < 12 else (0, 0, 0, 0)
            )
