"""Independent pixels and admission checks for the v4 SVG composition path."""

from __future__ import annotations

import hashlib
import io
from dataclasses import asdict
from pathlib import Path

import pytest
import resvg_py
from PIL import Image, PngImagePlugin
from pytest import MonkeyPatch

from beatwright.model import JsonObject
from beatwright.render.frames import render_draw_frames_svg
from beatwright.render.images import capture_image


def _row(
    identity: str,
    kind: str,
    color: tuple[float, float, int, float]
    | tuple[float, int, int, int]
    | tuple[int, ...]
    | tuple[int, int, int, float],
    *,
    opacity: float = 1,
    asset: JsonObject | None = None,
) -> JsonObject:
    row = {
        "id": identity,
        "kind": kind,
        "width": 6.0,
        "height": 6.0,
        "map": {"a": 1.0, "b": 0.0, "c": 0.0, "d": 1.0, "tx": 4.0, "ty": 4.0},
        "opacity": opacity,
        "color": {
            "r": color[0],
            "g": color[1],
            "b": color[2],
            "a": color[3],
            "space": "encoded_srgb",
        },
    }
    if asset is not None:
        row["asset"] = asset
    return row


def _pass(opacity: float = 0.5) -> JsonObject:
    return {
        "id": "group",
        "source_path": ["group"],
        "parent_id": None,
        "first": 0,
        "end": 2,
        "opacity": opacity,
        "bounds": {"x": 0, "y": 0, "width": 8, "height": 8},
    }


def _pixel(svg: str, point: tuple[int, int] = (4, 4)) -> tuple[int, ...]:
    png = resvg_py.svg_to_bytes(svg_string=svg, width=8, height=8)
    with Image.open(io.BytesIO(png)) as image:
        return image.convert("RGBA").getpixel(point)


def _output_pixel(svg: str, width: int, height: int, point: tuple[int, int]) -> tuple[int, ...]:
    svg = svg.replace('width="8" height="8"', f'width="{width}" height="{height}"', 1)
    png = resvg_py.svg_to_bytes(svg_string=svg, width=width, height=height, background="#0c1520")
    with Image.open(io.BytesIO(png)) as image:
        return image.convert("RGBA").getpixel(point)


def _source_over(
    source: tuple[int, int, int], alpha: float, destination: tuple[int, int, int]
) -> tuple[int, int, int]:
    return tuple(round(source[i] * alpha + destination[i] * (1 - alpha)) for i in range(3))


def test_isolated_opacity_composites_completed_overlap_once() -> None:
    red = _row("red", "rect", (1, 0, 0, 1))
    blue = _row("blue", "rect", (0, 0, 1, 1))
    frame = {
        "composition_profile": "encoded_srgb_source_over_v1",
        "drawables": [red, blue],
        "passes": [_pass()],
    }
    isolated = _pixel(render_draw_frames_svg(8, 8, [frame]))[:3]
    background = (12, 21, 32)
    expected = _source_over((0, 0, 255), 0.5, background)
    assert all(abs(actual - target) <= 1 for actual, target in zip(isolated, expected, strict=True))

    inherited = {
        **frame,
        "passes": [],
        "drawables": [{**red, "opacity": 0.5}, {**blue, "opacity": 0.5}],
    }
    inherited_pixel = _pixel(render_draw_frames_svg(8, 8, [inherited]))[:3]
    inherited_expected = _source_over((0, 0, 255), 0.5, _source_over((255, 0, 0), 0.5, background))
    assert all(
        abs(actual - target) <= 1
        for actual, target in zip(inherited_pixel, inherited_expected, strict=True)
    )
    assert isolated != inherited_pixel


def test_image_tint_preserves_source_alpha_and_multiplies_leaf_alpha(tmp_path: Path) -> None:
    image = Image.new("RGBA", (1, 1), (200, 100, 50, 128))
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    source = stream.getvalue()
    digest = hashlib.sha256(source).hexdigest()
    imported = tmp_path / "assets" / "imported"
    imported.mkdir(parents=True)
    (imported / f"{digest}.png").write_bytes(source)
    asset = asdict(capture_image(tmp_path, f"sha256:{digest}"))
    row = _row("image", "image", (0.5, 0.25, 1, 0.5), opacity=0.5, asset=asset)
    frame = {"composition_profile": "encoded_srgb_source_over_v1", "drawables": [row], "passes": []}
    svg = render_draw_frames_svg(8, 8, [frame], directory=tmp_path)
    assert 'color-interpolation-filters="sRGB"' in svg
    assert "0 0 0 1 0" in svg
    pixel = _pixel(svg)[:3]
    expected = _source_over((100, 25, 50), 128 / 255 * 0.25, (12, 21, 32))
    assert all(abs(actual - target) <= 2 for actual, target in zip(pixel, expected, strict=True))


def test_nested_pass_clip_is_in_canvas_space_and_preserves_draw_order() -> None:
    red = _row("red", "rect", (1, 0, 0, 1))
    blue = _row("blue", "rect", (0, 0, 1, 1))
    outer = {**_pass(1), "bounds": {"x": 0, "y": 0, "width": 6, "height": 8}}
    inner = {
        **_pass(0.5),
        "id": "inner",
        "parent_id": "group",
        "first": 1,
        "end": 2,
        "bounds": {"x": 4, "y": 0, "width": 4, "height": 8},
    }
    frame = {
        "composition_profile": "encoded_srgb_source_over_v1",
        "drawables": [red, blue],
        "passes": [outer, inner],
    }
    svg = render_draw_frames_svg(8, 8, [frame])
    assert all(
        abs(actual - target) <= 1
        for actual, target in zip(
            _pixel(svg)[:3], _source_over((0, 0, 255), 0.5, (255, 0, 0)), strict=True
        )
    )
    assert _pixel(svg, (6, 4))[:3] == (12, 21, 32)


def test_output_pixel_admission_precedes_svg_generation(monkeypatch: MonkeyPatch) -> None:
    frame = {
        "composition_profile": "encoded_srgb_source_over_v1",
        "drawables": [_row("r", "rect", (1, 0, 0, 1))],
        "passes": [{**_pass(), "end": 1}],
    }
    monkeypatch.setattr(
        "beatwright.render.composition_svg.append_composition_frame_svg",
        lambda *_args, **_kwargs: pytest.fail("SVG generation preceded surface admission"),
    )
    with pytest.raises(ValueError, match="16 Mi-pixel"):
        render_draw_frames_svg(8, 8, [frame], pixel_scale=512)


def test_mixed_legacy_and_composition_frames_keep_scene_draw_order() -> None:
    legacy_red = {
        "drawables": [
            {
                "id": "old-red",
                "kind": "rect",
                "width": 6.0,
                "height": 6.0,
                "opacity": 1.0,
                "fill": "#ff0000",
                "map": {"a": 1.0, "b": 0.0, "c": 0.0, "d": 1.0, "tx": 4.0, "ty": 4.0},
            }
        ]
    }
    composition_blue = {
        "composition_profile": "encoded_srgb_source_over_v1",
        "drawables": [_row("new-blue", "rect", (0, 0, 1, 0.5))],
        "passes": [],
    }
    legacy_green = {
        "drawables": [
            {
                "id": "old-green",
                "kind": "rect",
                "center_x": 4.0,
                "center_y": 4.0,
                "width": 6.0,
                "height": 6.0,
                "opacity": 0.25,
                "fill": "#00ff00",
            }
        ]
    }
    svg = render_draw_frames_svg(8, 8, [legacy_red, composition_blue, legacy_green])
    expected = _source_over((0, 255, 0), 0.25, _source_over((0, 0, 255), 0.5, (255, 0, 0)))
    assert all(abs(a - b) <= 1 for a, b in zip(_pixel(svg)[:3], expected, strict=True))


def test_tint_filter_work_is_admitted_even_without_passes(monkeypatch: MonkeyPatch) -> None:
    tinted_rows = [_row(f"tint-{i}", "image", (0.5, 1, 1, 1)) for i in range(9)]
    frame = {
        "composition_profile": "encoded_srgb_source_over_v1",
        "drawables": tinted_rows,
        "passes": [],
    }
    monkeypatch.setattr(
        "beatwright.render.composition_svg.append_composition_frame_svg",
        lambda *_args, **_kwargs: pytest.fail("SVG generation preceded filter-work admission"),
    )
    with pytest.raises(ValueError, match="32 Mi-pixel"):
        render_draw_frames_svg(8, 8, [frame], pixel_scale=256)


def test_invalid_pixel_scale_rejected_before_dimension_conversion() -> None:
    frame = {
        "composition_profile": "encoded_srgb_source_over_v1",
        "drawables": [],
        "passes": [],
    }
    with pytest.raises(ValueError, match="pixel scale"):
        render_draw_frames_svg(8, 8, [frame], pixel_scale=float("inf"))


def test_wide_video_letterbox_clips_unisolated_v4_drawable_to_logical_canvas() -> None:
    red = _row("overflow", "rect", (1, 0, 0, 1))
    red["width"] = 8.0
    red["height"] = 8.0
    red["map"]["tx"] = 0.0
    frame = {
        "composition_profile": "encoded_srgb_source_over_v1",
        "drawables": [red],
        "passes": [],
    }
    svg = render_draw_frames_svg(8, 8, [frame])
    assert _output_pixel(svg, 16, 8, (0, 4))[:3] == (12, 21, 32)
    assert _output_pixel(svg, 16, 8, (4, 4))[:3] == (255, 0, 0)


def test_tall_video_letterbox_clips_mixed_legacy_drawable_to_logical_canvas() -> None:
    legacy = {
        "drawables": [
            {
                "id": "old-overflow",
                "kind": "rect",
                "width": 8.0,
                "height": 8.0,
                "opacity": 1.0,
                "fill": "#ff0000",
                "map": {"a": 1.0, "b": 0.0, "c": 0.0, "d": 1.0, "tx": 4.0, "ty": 0.0},
            }
        ]
    }
    v4 = {
        "composition_profile": "encoded_srgb_source_over_v1",
        "drawables": [],
        "passes": [],
    }
    svg = render_draw_frames_svg(8, 8, [legacy, v4])
    assert _output_pixel(svg, 8, 16, (4, 0))[:3] == (12, 21, 32)
    assert _output_pixel(svg, 8, 16, (4, 4))[:3] == (255, 0, 0)


def test_repeated_v4_images_share_one_verified_png_and_embedding(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    pixels = Image.new("RGBA", (2, 1))
    pixels.putdata([(200, 100, 50, 128), (20, 240, 60, 255)])
    stream = io.BytesIO()
    pixels.save(stream, format="PNG")
    source = stream.getvalue()
    digest = hashlib.sha256(source).hexdigest()
    imported = tmp_path / "assets" / "imported"
    imported.mkdir(parents=True)
    (imported / f"{digest}.png").write_bytes(source)
    asset = asdict(capture_image(tmp_path, f"sha256:{digest}"))

    import beatwright.render.composition_svg as compositor

    original_read = compositor.read_image
    reads = []

    def counted_read(directory: Path, descriptor: JsonObject) -> bytes:
        reads.append(descriptor)
        return original_read(directory, descriptor)

    monkeypatch.setattr(compositor, "read_image", counted_read)
    rows = [_row(f"image-{i}", "image", (1, 1, 1, 1), asset=asset) for i in range(64)]
    frame = {
        "composition_profile": "encoded_srgb_source_over_v1",
        "drawables": rows,
        "passes": [],
    }
    svg = render_draw_frames_svg(8, 8, [frame], directory=tmp_path)
    assert len(reads) == 1
    assert svg.count("data:image/png;base64,") == 1
    assert svg.count('<use href="#composition-image-0"') == 64
    assert _pixel(svg, (2, 4))[:3] != _pixel(svg, (5, 4))[:3]


def test_mixed_legacy_image_use_matches_legacy_image_pixels(tmp_path: Path) -> None:
    pixels = Image.new("RGBA", (2, 2))
    pixels.putdata([(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 128), (255, 255, 0, 255)])
    stream = io.BytesIO()
    pixels.save(stream, format="PNG")
    source = stream.getvalue()
    digest = hashlib.sha256(source).hexdigest()
    imported = tmp_path / "assets" / "imported"
    imported.mkdir(parents=True)
    (imported / f"{digest}.png").write_bytes(source)
    asset = asdict(capture_image(tmp_path, f"sha256:{digest}"))
    old = {
        "drawables": [
            {
                "id": "old-image",
                "kind": "image",
                "width": 6.0,
                "height": 6.0,
                "opacity": 0.75,
                "map": {"a": 1.0, "b": 0.0, "c": 0.0, "d": 1.0, "tx": 4.0, "ty": 4.0},
                "asset": asset,
            }
        ]
    }
    v4 = {"composition_profile": "encoded_srgb_source_over_v1", "drawables": [], "passes": []}
    direct = render_draw_frames_svg(8, 8, [old], directory=tmp_path)
    shared = render_draw_frames_svg(8, 8, [old, v4], directory=tmp_path)
    assert shared.count("data:image/png;base64,") == 1
    for point in ((2, 2), (5, 2), (2, 5), (5, 5)):
        assert all(
            abs(a - b) <= 1
            for a, b in zip(_pixel(shared, point), _pixel(direct, point), strict=True)
        )


def test_v4_svg_serialized_size_checked_before_join(monkeypatch: MonkeyPatch) -> None:
    import beatwright.render.composition_svg as compositor

    monkeypatch.setattr(compositor, "MAX_SVG_CHARS", 100)
    frame = {"composition_profile": "encoded_srgb_source_over_v1", "drawables": [], "passes": []}
    with pytest.raises(ValueError, match="64 MiB serialized output"):
        render_draw_frames_svg(8, 8, [frame])


def test_distinct_source_pngs_with_same_capture_share_mixed_frame_embedding(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    image = Image.new("RGBA", (1, 1), (100, 150, 200, 255))
    sources = []
    imported = tmp_path / "assets" / "imported"
    imported.mkdir(parents=True)
    for index in range(2):
        stream = io.BytesIO()
        info = PngImagePlugin.PngInfo()
        info.add_text("source", f"variant-{index}")
        image.save(stream, format="PNG", pnginfo=info, compress_level=index)
        source = stream.getvalue()
        digest = hashlib.sha256(source).hexdigest()
        (imported / f"{digest}.png").write_bytes(source)
        sources.append(asdict(capture_image(tmp_path, f"sha256:{digest}")))
    assert sources[0]["source_ref"] != sources[1]["source_ref"]
    assert sources[0]["capture_sha256"] == sources[1]["capture_sha256"]

    import beatwright.render.composition_svg as compositor

    original_read = compositor.read_image
    reads = []

    def counted_read(directory: Path, descriptor: JsonObject) -> bytes:
        reads.append(descriptor)
        return original_read(directory, descriptor)

    monkeypatch.setattr(compositor, "read_image", counted_read)
    legacy = {
        "drawables": [
            {
                "id": "legacy",
                "kind": "image",
                "width": 2.0,
                "height": 2.0,
                "opacity": 1.0,
                "map": {"a": 1.0, "b": 0.0, "c": 0.0, "d": 1.0, "tx": 2.0, "ty": 4.0},
                "asset": sources[0],
            }
        ]
    }
    v4_image = _row("v4", "image", (1, 1, 1, 1), asset=sources[1])
    v4_image["width"] = 2.0
    v4_image["height"] = 2.0
    v4_image["map"]["tx"] = 6.0
    v4 = {
        "composition_profile": "encoded_srgb_source_over_v1",
        "drawables": [v4_image],
        "passes": [],
    }
    svg = render_draw_frames_svg(8, 8, [legacy, v4], directory=tmp_path)
    assert len(reads) == 1
    assert svg.count("data:image/png;base64,") == 1
    assert _pixel(svg, (2, 4))[:3] == (100, 150, 200)
    assert _pixel(svg, (6, 4))[:3] == (100, 150, 200)


def test_text_glyphs_overlap_before_outer_opacity(tmp_path: Path) -> None:
    from dataclasses import replace

    from beatwright.model.text_runs import build_text_run
    from beatwright.render.outlines import PaintPartition

    image = Image.new("RGBA", (1, 1), (255, 255, 255, 255))
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    source = stream.getvalue()
    digest = hashlib.sha256(source).hexdigest()
    imported = tmp_path / "assets" / "imported"
    imported.mkdir(parents=True)
    (imported / f"{digest}.png").write_bytes(source)
    asset = capture_image(tmp_path, f"sha256:{digest}")
    asset = replace(asset, source_ref=f"sha256:{asset.capture_sha256}")
    run = build_text_run(
        geometry_sha256="a" * 64,
        font_size=1,
        pixel_em=1,
        glyph_count=2,
        partitions=[PaintPartition(0, 1, 0), PaintPartition(1, 2, 1)],
        masks=[(0, 0, 0, asset), (1, 0, 0, asset)],
    )
    row = {
        "kind": "text",
        "text_run": run.to_dict(),
        "opacity": 0.5,
        "map": {"a": 1, "b": 0, "c": 0, "d": 1, "tx": 4, "ty": 4},
        "paints": [
            {"r": 1, "g": 0, "b": 0, "a": 0.5, "space": "encoded_srgb"},
            {"r": 0, "g": 0, "b": 1, "a": 0.5, "space": "encoded_srgb"},
        ],
    }
    frame = {"composition_profile": "encoded_srgb_source_over_v1", "drawables": [row], "passes": []}
    svg = render_draw_frames_svg(8, 8, [frame], directory=tmp_path)
    pixel = _pixel(svg)[:3]
    assert all(abs(a - b) <= 2 for a, b in zip(pixel, (39, 13, 84), strict=True))
