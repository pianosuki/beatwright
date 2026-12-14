"""Independent controls for admission ahead of SVG embedding and rendering."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL.Image import Image
from pytest import MonkeyPatch

from beatwright.model import JsonObject
from beatwright.model import composition as draw_composition
from beatwright.model.text_runs import GlyphContribution, TextRun
from beatwright.render import composition_svg as draw_compositor_svg
from beatwright.render.frames import admit_draw_frame_set, render_draw_frames_svg
from beatwright.render.svg_resources import SvgCost, cost_frames
from beatwright.runtime.scene import ImageAsset

PROFILE = "encoded_srgb_source_over_v1"
WHITE = {"r": 1.0, "g": 1.0, "b": 1.0, "a": 1.0, "space": "encoded_srgb"}
ASSET = {
    "source_ref": "sha256:" + "a" * 64,
    "capture_sha256": "a" * 64,
    "pixel_width": 1,
    "pixel_height": 1,
}


def row(kind: str, stage: int, *, offset: int = 0) -> JsonObject:
    size = 10 * stage
    matrix = {"a": 1.0, "b": 0.0, "c": 0.0, "d": 1.0, "tx": stage / 2 + offset, "ty": stage / 2}
    common = {
        "id": "r",
        "kind": kind,
        "map": matrix,
        "source_space": kind,
        "destination_space": "canvas",
        "source_path": ["r"],
        "opacity": 1.0,
    }
    if kind == "text":
        run = TextRun(
            "b" * 64, 16, 16, 1, (0,), (ImageAsset(**ASSET),), (GlyphContribution(0, 0, 0, 0, 0),)
        )
        common["map"] = {
            "a": size,
            "b": 0.0,
            "c": 0.0,
            "d": size,
            "tx": (stage - size) / 2 + offset,
            "ty": (stage - size) / 2,
        }
        return {**common, "text_run": run.to_dict(), "paints": [WHITE]}
    return {
        **common,
        "width": size,
        "height": size,
        "color": WHITE,
        **({"asset": ASSET} if kind == "image" else {}),
    }


def frame(
    rows: list[JsonObject], passes: list[JsonObject] | tuple[()] = (), *, composition: bool = True
) -> JsonObject:
    result = {"drawables": rows}
    if composition:
        result.update(composition_profile=PROFILE, passes=list(passes))
    return result


def cost(stage: int, frames: list[JsonObject]) -> SvgCost:
    return cost_frames(stage, stage, frames, output_width=stage, output_height=stage)


@pytest.mark.parametrize("stage", [64, 65])
@pytest.mark.parametrize(
    "kind,operator", [("rect", "opacity"), ("image", "image_effects"), ("text", "mask")]
)
def test_oversized_operators_enclose_observed_clamp_buffers(
    stage: int, kind: str, operator: str
) -> None:
    # The pinned resvg requested a 5W x 5H RGBA buffer in independent controls.
    measured = (5 * stage) ** 2 * 4
    c = cost(stage, [frame([row(kind, stage)])])
    root = next(layer for layer in c.layers if layer.owner == "canvas")
    item = next(layer for layer in c.layers if layer.operator == operator)
    assert root.source_bytes >= measured
    assert item.source_bytes >= measured
    assert c.max_buffer_bytes >= measured
    assert c.peak_live_bytes >= root.source_bytes + item.source_bytes + stage * stage * 4


@pytest.mark.parametrize("stage", [64, 65])
def test_pass_nested_peak_and_separate_allocation_volume(stage: int) -> None:
    passes = [
        {
            "id": "p",
            "parent_id": None,
            "first": 0,
            "end": 1,
            "opacity": 0.5,
            "bounds": {"x": 0, "y": 0, "width": stage, "height": stage},
        }
    ]
    c = cost(stage, [frame([row("rect", stage)], passes)])
    layers = {layer.owner: layer for layer in c.layers}
    measured = (5 * stage) ** 2 * 4
    assert layers["scene/0/pass/p"].source_bytes >= measured
    assert c.peak_live_bytes >= stage**2 * 4 + sum(
        layers[key].source_bytes for key in ("canvas", "scene/0/pass/p", "scene/0/row/0")
    )
    # Both sequential siblings count toward the total. Only one counts toward
    # peak live allocation.
    sibling = cost(stage, [frame([row("rect", stage), row("rect", stage)])])
    single = cost(stage, [frame([row("rect", stage)])])
    assert sibling.allocation_bytes > single.allocation_bytes
    assert sibling.peak_live_bytes == single.peak_live_bytes


@pytest.mark.parametrize(
    "metric,constant",
    [("peak_pixels", "MAX_SURFACE_PIXELS"), ("work_pixels", "MAX_PASS_WORK_PIXELS")],
)
def test_exact_budget_boundary_before_embedding(
    monkeypatch: MonkeyPatch, tmp_path: Path, metric: str, constant: str
) -> None:
    frames = [frame([row("image", 64)])]
    c = cost(64, frames)
    monkeypatch.setattr(draw_compositor_svg, "read_image", lambda *_: b"test")
    original = getattr(draw_composition, constant)
    assert getattr(c, metric) < original
    monkeypatch.setattr(draw_composition, constant, getattr(c, metric))
    assert admit_draw_frame_set(64, 64, frames, output_width=64, output_height=64) == c
    assert "data:image/png;base64" in render_draw_frames_svg(64, 64, frames, directory=tmp_path)
    monkeypatch.setattr(draw_composition, constant, getattr(c, metric) - 1)
    monkeypatch.setattr(
        draw_compositor_svg, "read_image", lambda *_: pytest.fail("read before admission")
    )
    with pytest.raises(ValueError, match="Composition exceeds"):
        render_draw_frames_svg(64, 64, frames, directory=tmp_path)


def test_unknown_geometry_uses_full_backend_clamp_and_invalid_output_refuses() -> None:
    r = row("rect", 64)
    r["map"]["tx"] = float("inf")
    c = cost(64, [frame([r])])
    assert all(layer.unknown_bounds for layer in c.layers)
    assert all(layer.source_bytes == 409600 for layer in c.layers)
    for output in (0, -1, 16385, True):
        with pytest.raises(ValueError):
            cost_frames(64, 64, [frame([row("rect", 64)])], output_width=output, output_height=64)


def test_legacy_and_shared_canvas_are_accounted() -> None:
    r = row("rect", 64)
    r["fill"] = "#ffffff"
    legacy = cost(64, [frame([r], composition=False)])
    combined = cost(64, [frame([r], composition=False), frame([row("rect", 64)])])
    assert not any(layer.owner == "canvas" for layer in legacy.layers)
    assert sum(layer.owner == "canvas" for layer in combined.layers) == 1
    assert combined.allocation_bytes > legacy.allocation_bytes


def test_structural_capture_cost_before_native_and_output(monkeypatch: MonkeyPatch) -> None:
    from fractions import Fraction

    from beatwright.render.capture_cost import estimate_capture
    from beatwright.targets.osu import bake as draw_osu_bake
    from test_visibility_scope import _legacy

    held = _legacy([("big", "edge", "#ffffff", 0, 30)])
    scene = held.draws["shared"]
    monkeypatch.setattr(
        draw_osu_bake, "open_native", lambda *_: pytest.fail("native session opened")
    )
    estimate = estimate_capture((scene,), ((0, 0),), Fraction(0), width=127, height=129)
    # The 127 x 129 visible rectangle is a physical lower bound on its source layer.
    assert estimate.svg_max_buffer_bytes >= 127 * 129 * 4
    assert estimate.svg_peak_live_bytes >= 2 * 127 * 129 * 4
    assert estimate.svg_layer_count >= 1


@pytest.mark.parametrize("stage", [64, 65])
def test_offstage_and_scaled_fit_keep_physical_buffers_bounded(stage: int) -> None:
    offstage = frame([row("rect", stage, offset=3 * stage)])
    c = cost_frames(
        stage,
        stage,
        [offstage],
        output_width=2 * stage,
        output_height=2 * stage,
        fitted_viewport=True,
    )
    layers = {layer.owner: layer for layer in c.layers}
    assert {"fitted_viewport", "canvas", "scene/0/row/0"} <= layers.keys()
    # The scaled 10-stage rectangle exceeds the backend's five-output clamp.
    assert layers["canvas"].source_bytes >= (5 * 2 * stage) ** 2 * 4
    assert layers["fitted_viewport"].source_bytes >= (5 * 2 * stage) ** 2 * 4


def test_default_unit_box_is_included_in_root_and_pass_unions() -> None:
    r = row("rect", 64, offset=200)
    r["width"] = r["height"] = 2
    passes = [{"id": "p", "parent_id": None, "first": 0, "end": 1}]
    c = cost(64, [frame([r], passes)])
    layers = {layer.owner: layer for layer in c.layers}
    # The root/pass must span the distant rectangle and (0, 0)-(1, 1),
    # since a disappeared child leaves the backend's default box.
    assert layers["canvas"].width >= 233
    assert layers["scene/0/pass/p"].width >= 233


@pytest.mark.parametrize("collapse", ["width", "determinant", "near_zero"])
def test_collapsed_geometry_uses_unknown_full_clamp(collapse: str) -> None:
    r = row("rect", 64)
    if collapse == "width":
        r["width"] = 1e-60
    elif collapse == "determinant":
        r["map"].update(a=1.0, b=1.0, c=1.0, d=1.0)
    else:
        r["map"].update(a=1e-9, b=0.0, c=0.0, d=1.0)
    c = cost(64, [frame([r])])
    assert all(layer.unknown_bounds and layer.source_bytes == 409600 for layer in c.layers)


def test_text_local_default_unit_box_is_included() -> None:
    from beatwright.render.svg_bounds import sampled_row_bounds

    r = row("text", 64)
    # The glyph mask's local bounds are 0..1. Move the glyph to x=100 so the
    # text opacity group's possible default unit box spans the gap.
    r["text_run"] = TextRun(
        "b" * 64,
        16,
        16,
        1,
        (0,),
        (ImageAsset(**ASSET),),
        (GlyphContribution(0, 0, 100, 0, 0),),
    ).to_dict()
    r["map"] = {"a": 1, "b": 0, "c": 0, "d": 1, "tx": 0, "ty": 0}
    bounds = sampled_row_bounds(
        r, canvas_width=64, canvas_height=64, output_width=64, output_height=64
    )
    assert bounds.overall is not None
    assert bounds.overall[0] <= 0 and bounds.overall[2] >= 101


@pytest.mark.parametrize(
    "width,height,live,allocation",
    [
        (1638, 1, 24573, 24573),
        (1639, 1, 24576, 24591),
        (1, 1638, 18, 18),
        (1, 1639, 18, 36),
    ],
)
def test_scanline_tiles_across_8191_boundary(
    width: int, height: int, live: int, allocation: int
) -> None:
    # Empty legacy frames have only the single global fill in the charge.
    c = cost_frames(width, height, [], output_width=width, output_height=height)
    assert c.scanline_live_bytes == live
    assert c.scanline_allocation_bytes == allocation
    assert c.peak_live_bytes >= 2 * width * height * 4 + live
    assert c.allocation_bytes >= 2 * width * height * 4 + allocation


@pytest.mark.parametrize(("kind", "fills"), [("rect", 3), ("image", 7), ("text", 6)])
def test_scanline_volume_counts_operator_fills(kind: str, fills: int) -> None:
    c = cost(64, [frame([row(kind, 64)])])
    # One global fill, a canvas clip, and one rect, five image-effect,
    # or one text-opacity plus three glyph-mask fills, respectively.
    assert c.scanline_live_bytes == 963
    assert c.scanline_allocation_bytes == fills * 963


def test_sampled_capture_over_structural_bound_refuses_before_embedding_and_backend(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    from fractions import Fraction
    from types import SimpleNamespace

    from beatwright.render.capture_cost import estimate_capture
    from beatwright.targets.osu import bake as draw_osu_bake
    from test_visibility_scope import _legacy

    scene = _legacy([("small", "inner", "#ffffff", 0, 30)]).draws["shared"]
    structural = estimate_capture(
        (scene,), ((0, 0),), Fraction(0), width=127, height=129, fitted_viewport=True
    )
    sampled = frame([row("image", 127)])
    op = SimpleNamespace(raster_width=127, raster_height=129, capture_cost=structural)
    output = tmp_path / "retained.png"
    output.write_bytes(b"previous complete output")
    monkeypatch.setattr(
        draw_compositor_svg, "read_image", lambda *_: pytest.fail("read after mismatch")
    )
    monkeypatch.setattr(
        draw_osu_bake.resvg_py,
        "svg_to_bytes",
        lambda **_: pytest.fail("backend called after mismatch"),
    )
    with pytest.raises(ValueError, match=r"Sampled SVG .* exceed admitted capture bound"):
        draw_osu_bake._render(scene, op, sampled, tmp_path, {})
    assert output.read_bytes() == b"previous complete output"


def test_nested_full_canvas_logical_peak_refuses_before_capture(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    from beatwright.author import (
        Canvas,
        CanvasRect,
        Group,
        Isolation,
        Rect,
        Scene,
        Transform,
        at_ms,
    )
    from beatwright.render.svg_resources import cost_selection
    from beatwright.runtime.scene import validate_draw_scene
    from beatwright.targets.osu.bake import admit_osu_plans
    from beatwright.targets.osu.commands import DrawOsuUnsupported
    from beatwright.targets.osu.scene_plan import plan_osu_scene

    window = (at_ms(0), at_ms(100))
    node = Rect("tiny", window, 4, 4, "#ffffff", transform=Transform(position=(20, 20)))
    for index in range(6):
        node = Group(
            f"pass_{index}",
            window,
            (node,),
            isolation=Isolation(CanvasRect(0, 0, 960, 540), 0.5),
        )
    scene = validate_draw_scene(
        Scene("nested", Canvas(960, 540), (node,), compositing_profile=PROFILE).lower().to_dict()
    )
    physical = cost_selection((scene,), ((0, 0),), output_width=960, output_height=540)
    assert physical.peak_pixels < 2_000_000
    monkeypatch.setattr(draw_composition, "MAX_SURFACE_PIXELS", 2_000_000)
    monkeypatch.setattr(draw_compositor_svg, "read_image", lambda *_: pytest.fail("asset read"))
    monkeypatch.setattr(
        "beatwright.targets.osu.bake.resvg_py.svg_to_bytes",
        lambda **_: pytest.fail("backend called"),
    )
    plan = plan_osu_scene(scene, {"canvas": {"width": 960, "height": 540}})
    with pytest.raises(DrawOsuUnsupported, match=r"surface|peak"):
        admit_osu_plans([plan], allow_static_bake=True)
    assert not list(tmp_path.iterdir())


def test_flat_timeline_admission_retains_ordered_image_and_count_limits() -> None:
    image = row("image", 64)
    images = frame([image] * 65)
    with pytest.raises(ValueError, match="64 drawables"):
        cost(64, [images])
    admitted = cost_frames(
        64, 64, [images], output_width=64, output_height=64, flat_image_timeline=True
    )
    assert len([layer for layer in admitted.layers if layer.operator == "opacity"]) == 65
    with pytest.raises(ValueError, match="1024 drawables"):
        cost_frames(
            64,
            64,
            [frame([image] * 1025)],
            output_width=64,
            output_height=64,
            flat_image_timeline=True,
        )
    with pytest.raises(ValueError, match="without isolation passes"):
        cost_frames(
            64,
            64,
            [frame([image], passes=[{}])],
            output_width=64,
            output_height=64,
            flat_image_timeline=True,
        )


def test_transparent_timeline_rows_do_not_inflate_resource_admission() -> None:
    image = row("image", 64)
    hidden = {**image, "opacity": 0}
    kwargs = {"output_width": 64, "output_height": 64, "flat_image_timeline": True}
    assert cost_frames(64, 64, [frame([hidden, image, hidden])], **kwargs) == cost_frames(
        64, 64, [frame([image])], **kwargs
    )


def test_flat_timeline_accounts_for_tint_filter_only_when_emitted() -> None:
    image = row("image", 64)
    tinted = {**image, "color": {**WHITE, "r": 0.5}}
    admitted = cost_frames(
        64,
        64,
        [frame([image, tinted])],
        output_width=64,
        output_height=64,
        flat_image_timeline=True,
    )
    assert [layer.operator for layer in admitted.layers if "/row/" in layer.owner] == [
        "opacity",
        "image_effects",
    ]


def test_flat_timeline_culls_only_proven_offscreen_images() -> None:
    from beatwright.render.svg_resources import visible_timeline_frames

    visible = row("image", 64)
    offscreen = row("image", 64, offset=100_000)
    near_edge = row("image", 64, offset=355)
    uncertain = {**visible, "map": {}}
    frames = [frame([offscreen, visible, near_edge, uncertain])]
    result = visible_timeline_frames(frames, viewport=(64, 64, 64, 64))
    assert result[0]["drawables"] == [visible, near_edge, uncertain]
    assert frames[0]["drawables"] == [offscreen, visible, near_edge, uncertain]


def test_unscaled_flat_timeline_charges_fill_without_unit_opacity_layer() -> None:
    image = row("image", 64)
    translucent = {**image, "opacity": 0.5}
    tinted = {**image, "color": {**WHITE, "r": 0.5}}
    cost = cost_frames(
        64,
        64,
        [frame([image, translucent, tinted])],
        output_width=64,
        output_height=64,
        flat_image_timeline=True,
        viewport_clips_flat_images=True,
    )
    direct, opacity, effects = cost.layers
    assert (direct.operator, opacity.operator, effects.operator) == (
        "image",
        "opacity",
        "image_effects",
    )
    assert direct.source_bytes == direct.allocation_bytes == 0
    assert cost.decode_bytes == 12
    assert cost.scanline_allocation_bytes > cost.scanline_live_bytes


def test_flat_timeline_uses_the_actual_local_tint_region_budget() -> None:
    sprite = {
        **row("image", 320),
        "width": 1,
        "height": 1,
        "color": {**WHITE, "r": 0.5},
    }
    admitted = admit_draw_frame_set(
        320,
        320,
        [frame([sprite] * 600)],
        output_width=320,
        output_height=320,
        flat_image_timeline=True,
        viewport_clips_flat_images=True,
    )
    assert len(admitted.layers) == 600
    assert max(layer.width * layer.height for layer in admitted.layers) < 320 * 320


@pytest.mark.parametrize(
    ("axis", "near", "far"),
    [("tx", -11, -100), ("tx", 75, 164), ("ty", -11, -100), ("ty", 75, 164)],
)
def test_flat_timeline_culling_keeps_rotated_images_within_edge_halo(
    axis: str, near: int, far: int
) -> None:
    from beatwright.render.svg_resources import visible_timeline_frames

    sprite = row("image", 64)
    rotation = {"a": 0.6, "b": 0.8, "c": -0.8, "d": 0.6, "tx": 32, "ty": 32}
    near_row = {**sprite, "width": 12, "height": 12, "map": {**rotation, axis: near}}
    far_row = {**near_row, "map": {**rotation, axis: far}}
    result = visible_timeline_frames([frame([near_row, far_row])], viewport=(64, 64, 64, 64))
    assert result[0]["drawables"] == [near_row]


@pytest.mark.parametrize("transparent", [False, True])
def test_unscaled_flat_timeline_clips_at_root_viewport(
    monkeypatch: MonkeyPatch, tmp_path: Path, transparent: bool
) -> None:
    import io

    import resvg_py
    from PIL import Image, ImageChops

    source = io.BytesIO()
    Image.new("RGBA", (1, 1), (200, 90, 250, 190)).save(source, format="PNG")
    monkeypatch.setattr(draw_compositor_svg, "read_image", lambda *_: source.getvalue())
    image = row("image", 64, offset=320)
    tinted = {**row("image", 64), "color": {**WHITE, "r": 0.5}, "opacity": 0.5}
    frames = [frame([image, tinted])]
    options = {"directory": tmp_path, "transparent": transparent}
    reference = render_draw_frames_svg(64, 64, frames, **options)
    flat = render_draw_frames_svg(64, 64, frames, flat_image_timeline=True, **options)
    scaled = render_draw_frames_svg(
        64, 64, frames, flat_image_timeline=True, pixel_scale=1.25, **options
    )
    proportional = render_draw_frames_svg(
        64, 64, frames, flat_image_timeline=True, output_size=(80, 80), **options
    )
    assert "composition-canvas-clip" in reference
    assert "composition-canvas-clip" not in flat
    assert "composition-canvas-clip" in scaled
    assert "composition-canvas-clip" not in proportional
    assert 'width="80" height="80" viewBox="0 0 64 64"' in proportional

    def pixels(svg: str) -> Image:
        return Image.open(io.BytesIO(resvg_py.svg_to_bytes(svg_string=svg))).convert("RGBA")

    difference = ImageChops.difference(pixels(reference), pixels(flat))
    assert max(high for _, high in difference.getextrema()) <= 1
    proportionally_clipped = scaled.replace('width="64" height="64"', 'width="80" height="80"', 1)
    difference = ImageChops.difference(pixels(proportionally_clipped), pixels(proportional))
    assert max(high for _, high in difference.getextrema()) <= 2


def test_scoped_viewport_worker_admits_only_flat_root_layers() -> None:
    image = {**row("image", 64), "opacity": 0.5}
    tinted = {**image, "color": {**WHITE, "r": 0.5}}
    frames = [frame([image, tinted])]
    dimensions = {"output_width": 64, "output_height": 64}
    with pytest.raises(ValueError, match="qualified flat-image viewport"):
        cost_frames(64, 64, frames, crop_flat_layers=True, **dimensions)
    options = {
        **dimensions,
        "flat_image_timeline": True,
        "viewport_clips_flat_images": True,
    }
    original = cost_frames(64, 64, frames, **options)
    cropped = cost_frames(64, 64, frames, crop_flat_layers=True, **options)
    assert [layer.operator for layer in cropped.layers] == ["opacity", "image_effects"]
    assert all(layer.width <= 64 and layer.height <= 64 for layer in cropped.layers)
    assert cropped.decode_bytes == original.decode_bytes
    assert cropped.work_pixels < original.work_pixels


def test_preview_shortcut_keeps_guarded_edge_images() -> None:
    from beatwright.render.svg_resources import visible_timeline_frames
    from beatwright.render.timeline_visibility import visible_timeline_frame

    picture = row("image", 64)
    near = {
        **picture,
        "width": 72,
        "height": 72,
        "map": {
            "a": 0.6153846043613708,
            "b": 0,
            "c": 0,
            "d": 0.6153846043613708,
            "tx": 544.5283177570093,
            "ty": -35.93246495327104,
        },
    }
    far = {**near, "map": {**near["map"], "ty": -240}}
    frames = [frame([near, far])]
    (baseline,) = visible_timeline_frames(frames, viewport=(960, 540, 960, 540))
    assert baseline["drawables"] == [near]
    assert visible_timeline_frame(frames[0], 960, 540) == baseline
