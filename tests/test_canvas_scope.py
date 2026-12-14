"""Check edge cases in physical output identity and shared clipping independently."""

from __future__ import annotations

from fractions import Fraction
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from pytest import MonkeyPatch

from beatwright.author import (
    Canvas,
    CanvasRect,
    Curve,
    Group,
    Isolation,
    Rect,
    Scene,
    Transform,
    at_ms,
    curve,
    srgb,
    step,
)
from beatwright.model import JsonObject
from beatwright.model.affine import Point, Space
from beatwright.model.composition import ENCODED_PROFILE
from beatwright.model.curves import Scalar
from beatwright.model.ir.signals import Constant, EvaluationProgram, Ref, Signal
from beatwright.runtime.resources import ValidatedSceneSet, validate_scene_set
from beatwright.runtime.scene import DrawScene
from beatwright.runtime.scene import Rect as LegacyRect
from beatwright.targets.osu.planning import plan_draw_set, prepare_draw_set

WIDTH, HEIGHT = 127, 129
PROJECT = {"canvas": {"width": WIDTH, "height": HEIGHT}}
WINDOW = at_ms(20), at_ms(121)


def legacy(
    name: str,
    *,
    center: tuple[float, float] | tuple[int, int] = (32, 32),
    size: tuple[int, int] = (10, 10),
) -> JsonObject:
    canvas = Space("canvas")
    program = EvaluationProgram(
        "constant",
        spaces=(canvas,),
        signals=(
            Signal("center", Constant(Point(*center, canvas))),
            Signal("opacity", Constant(Scalar(1.0))),
        ),
    )
    return DrawScene(
        program,
        name,
        name,
        canvas,
        WIDTH,
        HEIGHT,
        20,
        121,
        (LegacyRect("same", Ref("center"), Ref("opacity"), *size, "#00ff00"),),
    ).to_dict()


def colored_scene(
    name: str,
    rgb: str,
    *,
    crop: CanvasRect | None = None,
    opacity: Curve | int = 1,
    composition: bool = True,
) -> JsonObject:
    leaf = Rect(
        "same",
        WINDOW,
        2 * WIDTH,
        HEIGHT,
        srgb(rgb) if composition else rgb,
        transform=Transform(position=(0, HEIGHT / 2), scale=(1, 1) if composition else (-1, 1)),
        opacity=opacity,
    )
    if crop:
        leaf = Group("group", WINDOW, (leaf,), isolation=Isolation(crop, 0.5))
    return (
        Scene(
            name,
            Canvas(WIDTH, HEIGHT),
            (leaf,),
            compositing_profile=ENCODED_PROFILE if composition else None,
        )
        .lower()
        .to_dict()
    )


def resources(*scenes: JsonObject) -> ValidatedSceneSet:
    return validate_scene_set({scene["id"]: scene for scene in scenes})


def unexpected_sample(*_args: object, **_kwargs: object) -> None:
    pytest.fail(
        "The planner sampled a spatial capture before admission or for discarded direct output"
    )


@pytest.mark.parametrize("names", [("implicit_canvas_clip",), ("a", "b")])
def test_proved_interior_legacy_commands_are_direct_even_on_a_fractional_canvas(
    names: tuple[str, ...], tmp_path: Path
) -> None:
    held = resources(*(legacy(name) for name in names))
    outputs, report = prepare_draw_set(held, PROJECT, directory=tmp_path, sample=unexpected_sample)
    assert report["estimated_costs"]["static_bakes"] == 0
    assert [o.source_scene_ids for o in outputs] == [(name,) for name in names]
    assert all(o.scope_id is None and not o.bakes for o in outputs)


def test_fused_mixed_plan_does_not_run_discarded_v3_direct_evaluator(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    import beatwright.targets.osu.affine as affine

    first = colored_scene("legacy_affine", "#ff0000", composition=False)
    second = colored_scene("composited", "#0000ff")
    assert first["version"] == 3
    monkeypatch.setattr(affine, "open_native", unexpected_sample)
    _, report = plan_draw_set(
        resources(first, second), PROJECT, directory=tmp_path, allow_static_bake=True
    )
    assert report["ready"] and report["estimated_costs"]["static_bakes"] == 1


@pytest.mark.parametrize(
    ("limit", "cost"),
    [
        ("MAX_BAKES", "static_bakes"),
        ("MAX_BAKE_WORK", "raster_work_pixels_upper_bound"),
        ("MAX_ASSET_PIXELS", "raster_asset_pixels_upper_bound"),
        ("MAX_DIRECT_COMMANDS", "commands_upper_bound"),
    ],
)
def test_each_shared_budget_refuses_before_sampling(
    limit: str, cost: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    import beatwright.targets.osu.bake as bake
    from beatwright.targets.osu.commands import DrawOsuUnsupported

    held = resources(colored_scene("red", "#ff0000"), colored_scene("blue", "#0000ff"))
    _, report = plan_draw_set(held, PROJECT, directory=tmp_path, allow_static_bake=True)
    monkeypatch.setattr(bake, limit, report["estimated_costs"][cost] - 1)
    with pytest.raises(DrawOsuUnsupported):
        prepare_draw_set(
            held, PROJECT, directory=tmp_path, allow_static_bake=True, sample=unexpected_sample
        )


def test_equal_one_millisecond_layer_flashes_are_not_an_outer_fade(tmp_path: Path) -> None:
    flash = curve(0, (step(at_ms(78), 0.5), step(at_ms(79), 0)))
    held = resources(
        colored_scene("red", "#ff0000", opacity=flash),
        colored_scene("blue", "#0000ff", opacity=flash),
    )
    _, report = plan_draw_set(held, PROJECT, directory=tmp_path, allow_static_bake=True)
    assert not report["ready"] and report["issue"]


def test_repeated_group_ids_keep_distinct_clips_and_layer_opacity(tmp_path: Path) -> None:
    held = resources(
        colored_scene("z_red", "#ff0000", crop=CanvasRect(0, 0, WIDTH, 90)),
        colored_scene("a_blue", "#0000ff", crop=CanvasRect(0, 45, WIDTH, 84)),
    )
    samples = []

    def sample(scene_id: str, t: Fraction) -> JsonObject:
        scene = held.draws[scene_id]
        (row,) = scene.rects
        (isolation,) = scene.composition.passes
        samples.append((scene_id, t))
        return {
            "composition_profile": ENCODED_PROFILE,
            "passes": [{**isolation.to_dict(), "opacity": 0.5}],
            "drawables": [
                {
                    "id": row.id,
                    "kind": "rect",
                    "width": row.width,
                    "height": row.height,
                    "map": {"a": 1, "b": 0, "c": 0, "d": 1, "tx": 0, "ty": HEIGHT / 2},
                    "opacity": 1,
                    "color": {
                        "space": "encoded_srgb",
                        "r": int(scene_id == "z_red"),
                        "g": 0,
                        "b": int(scene_id == "a_blue"),
                        "a": 1,
                    },
                }
            ],
        }

    (output,), report = prepare_draw_set(
        held, PROJECT, directory=tmp_path, allow_static_bake=True, sample=sample
    )
    assert samples == [("z_red", 20), ("a_blue", 20)]
    (emission,) = report["outputs"]
    assert [p["scene_id"] for p in emission["passes"]] == ["z_red", "a_blue"]
    assert emission["passes"][0]["id"] == emission["passes"][1]["id"]
    (record,) = output.bakes
    left, top = record["crop"][:2]
    with Image.open(BytesIO(output.assets[0][1])) as texture:
        # Interior pixels separately expose the two clip masks, layer order and alpha.
        for y, expected in [
            (100, (255, 0, 0, 128)),
            (260, (85, 0, 170, 192)),
            (460, (0, 0, 255, 128)),
        ]:
            rgba = texture.getpixel((400 - left, y - top))
            assert max(abs(v - e) for v, e in zip(rgba, expected, strict=True)) <= 1


def test_compositor_admission_failure_is_inspectable_before_capture(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    import beatwright.model.composition as compositor

    held = resources(colored_scene("red", "#ff0000"), colored_scene("blue", "#0000ff"))
    monkeypatch.setattr(compositor, "MAX_SURFACE_PIXELS", 960 * 540 - 1)
    _, report = plan_draw_set(held, PROJECT, directory=tmp_path, allow_static_bake=True)
    assert not report["ready"] and "surface" in report["issue"].lower()


@pytest.mark.parametrize(("count", "expected_edge_alpha"), [(1, 144), (2, 180)])
def test_legacy_rectangles_on_fractional_viewport_need_physical_clip(
    count: int, expected_edge_alpha: int, tmp_path: Path
) -> None:
    held = resources(
        *(
            legacy(f"legacy{i}", center=(WIDTH / 2, HEIGHT / 2), size=(WIDTH, HEIGHT))
            for i in range(count)
        )
    )
    _, report = plan_draw_set(held, PROJECT, directory=tmp_path)
    assert not report["ready"] and "direct-only" in report["issue"]

    def sample(scene_id: str, time: Fraction) -> JsonObject:
        assert scene_id in held.draws and time == 20
        return {
            "drawables": [
                {
                    "id": "same",
                    "kind": "rect",
                    "center_x": WIDTH / 2,
                    "center_y": HEIGHT / 2,
                    "width": WIDTH,
                    "height": HEIGHT,
                    "opacity": 1,
                    "fill": "#00ff00",
                }
            ]
        }

    (output,), _ = prepare_draw_set(
        held, PROJECT, directory=tmp_path, allow_static_bake=True, sample=sample
    )
    left, top = output.bakes[0]["crop"][:2]
    # Values come from the independent native SVG fitted to a transparent stage.
    with Image.open(BytesIO(output.assets[0][1])) as texture:
        pixel = texture.getpixel((214 - left, 200 - top))
    assert pixel[:3] == (0, 255, 0) and abs(pixel[3] - expected_edge_alpha) <= 1


def test_pure_legacy_scope_checks_serialized_size_before_resvg(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    import resvg_py

    import beatwright.render.composition_svg as compositor

    held = resources(legacy("edge", center=(WIDTH / 2, HEIGHT / 2), size=(WIDTH, HEIGHT)))
    monkeypatch.setattr(compositor, "MAX_SVG_CHARS", 64)

    def forbidden_raster(**_args: object) -> None:
        pytest.fail("All-legacy shared capture skipped SVG byte admission")

    monkeypatch.setattr(resvg_py, "svg_to_bytes", forbidden_raster)
    frame = {
        "drawables": [
            {
                "id": "same",
                "kind": "rect",
                "center_x": WIDTH / 2,
                "center_y": HEIGHT / 2,
                "width": WIDTH,
                "height": HEIGHT,
                "opacity": 1,
                "fill": "#00ff00",
            }
        ]
    }
    with pytest.raises(ValueError, match="SVG"):
        prepare_draw_set(
            held, PROJECT, directory=tmp_path, allow_static_bake=True, sample=lambda *_: frame
        )


def test_pure_affine_images_share_capture_without_adding_logical_clip(tmp_path: Path) -> None:
    import hashlib
    from dataclasses import asdict

    import resvg_py
    from PIL import ImageChops

    from beatwright.render.frames import render_draw_frames_svg
    from beatwright.render.images import capture_image

    source = Image.new("RGBA", (2, 1), "#ff0000")
    source.putpixel((1, 0), (0, 0, 255, 255))
    encoded = BytesIO()
    source.save(encoded, format="PNG")
    data = encoded.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    source_dir = tmp_path / "assets" / "imported"
    source_dir.mkdir(parents=True)
    (source_dir / f"{digest}.png").write_bytes(data)
    descriptor = asdict(capture_image(tmp_path, f"sha256:{digest}"))
    row = {
        "id": "reused",
        "kind": "image",
        "asset": descriptor,
        "width": 12,
        "height": 6,
        "opacity": 1,
        "map": {"a": -1, "b": 0, "c": 0, "d": 1, "tx": 10, "ty": 16},
    }
    frames = [
        {"drawables": [row]},
        {"drawables": [{**row, "map": {**row["map"], "tx": 23}}]},
    ]
    opaque = render_draw_frames_svg(32, 32, frames, directory=tmp_path)
    transparent = render_draw_frames_svg(32, 32, frames, directory=tmp_path, transparent=True)
    assert transparent.count("data:image/png;base64,") == 1
    assert "composition-canvas-clip" not in transparent
    reconstructed = Image.new("RGBA", (32, 32), "#0c1520")
    reconstructed.alpha_composite(
        Image.open(BytesIO(resvg_py.svg_to_bytes(svg_string=transparent)))
    )
    reference = Image.open(BytesIO(resvg_py.svg_to_bytes(svg_string=opaque))).convert("RGB")
    assert reference.getpixel((5, 16))[2] > 200
    diff = ImageChops.difference(reference, reconstructed.convert("RGB"))
    assert max(high for _, high in diff.getextrema()) <= 1
