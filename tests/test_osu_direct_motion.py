"""Elementary direct motion admission remains structural and bounded."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from beatwright.author import (
    Canvas,
    Curve,
    Rect,
    Scene,
    Transform,
    at_ms,
    curve,
    rad,
    srgb,
    step,
    tween,
)
from beatwright.runtime.scene import ValidatedDrawScene, validate_draw_scene
from beatwright.targets.osu.commands import DrawOsuUnsupported
from beatwright.targets.osu.motion import MotionProof, emit_direct_leaf


def make_scene(
    *,
    position: Curve | tuple[int, int] | None = None,
    rotation: Curve | None = None,
    opacity: Curve | int = 1,
    scale: tuple[int, int] = (1, 1),
    pivot: tuple[int, int] = (0, 0),
) -> ValidatedDrawScene:
    position = (
        position
        if position is not None
        else curve((100, 100), (tween(at_ms(0), at_ms(100), (100, 100), (200, 150)),))
    )
    return validate_draw_scene(
        Scene(
            "motion",
            Canvas(960, 540),
            (
                Rect(
                    "r",
                    (at_ms(0), at_ms(100)),
                    20,
                    10,
                    srgb("#804020"),
                    transform=Transform(
                        position=position,
                        rotation=rad(0) if rotation is None else rotation,
                        scale=scale,
                        pivot=pivot,
                    ),
                    opacity=opacity,
                ),
            ),
            compositing_profile="encoded_srgb_source_over_v1",
        )
        .lower()
        .to_dict()
    )


def test_continuous_translation_has_analytic_swept_bounds_and_commands() -> None:
    scene = make_scene(scale=(2, 3), opacity=curve(1, (tween(at_ms(0), at_ms(100), 1, 0),)))
    proof = MotionProof(json.loads(scene.plan)).prove(scene.rects[0])
    assert proof.x.default == 100
    assert proof.y.default == 100
    assert proof.logical_bounds[0] < 80
    assert proof.logical_bounds[2] > 220
    projection = {
        "source_width": 960,
        "source_height": 540,
        "scale": 1,
        "offset_x": 0,
        "offset_y": 0,
    }
    lines, assets, count, metadata = emit_direct_leaf(
        scene, scene.rects[0], projection, proof=proof
    )
    assert count == len(lines) - 1
    assert len(assets) == 1
    assert any("_MX,0,0,100," in line for line in lines)
    assert any("_F,0,0,100,1.0,0" in line for line in lines)
    assert metadata["policy"] == "elementary_positive_diagonal_motion_v1"
    assert proof.physical_bounds(projection)[0] < proof.logical_bounds[0]


def test_steps_include_away_and_return_and_finite_support() -> None:
    scene = make_scene(
        position=curve((100, 100), (step(at_ms(20), (200, 100)), step(at_ms(60), (100, 100))))
    )
    proof = MotionProof(json.loads(scene.plan)).prove(scene.rects[0])
    assert proof.x.segments == ((20, 20, 200, 200), (60, 60, 100, 100))
    assert proof.logical_bounds[2] > 210


def test_static_maps_retain_old_treatment_and_rotation_refuses() -> None:
    static = make_scene(position=(100, 100))
    assert MotionProof(json.loads(static.plan)).try_proof(static.rects[0]) is None
    rotating = make_scene(rotation=curve(rad(0), (tween(at_ms(0), at_ms(100), rad(0), rad(1)),)))
    with pytest.raises(DrawOsuUnsupported, match="constant basis"):
        MotionProof(json.loads(rotating.plan)).prove(rotating.rects[0])


def test_nonlinear_translation_refuses_without_sampling() -> None:
    scene = make_scene()
    plan = json.loads(scene.plan)
    plan["curves"][0]["tweens"][0]["ease"] = "smoothstep_v1"
    with pytest.raises(DrawOsuUnsupported, match="Nonlinear easing"):
        MotionProof(plan).prove(scene.rects[0])


def test_structurally_animated_opacity_product_refuses() -> None:
    scene = make_scene()
    plan = json.loads(scene.plan)
    proof = MotionProof(plan)
    # Opacity admission uses the same product proof. It rejects lowering two
    # varying operands to a single linear fade.
    alpha = next(
        node for node in plan["instructions"] if node["id"] == scene.rects[0].opacity_ref.id
    )
    position = plan["instructions"][0]
    assert alpha["op"] == "constant_v1"
    assert position["op"] == "binding_read_v1"
    assert proof.position(position["id"], 0, 100)[0].values == (100, 100, 200)


def test_large_cancelling_pivot_is_refused() -> None:
    scene = make_scene(pivot=(2**60, 0))
    with pytest.raises(DrawOsuUnsupported, match="Nonzero pivot"):
        MotionProof(json.loads(scene.plan)).prove(scene.rects[0])


def test_two_varying_opacity_factors_do_not_become_linear() -> None:
    from beatwright.author import Group

    alpha = curve(1, (tween(at_ms(0), at_ms(100), 1, 0),))
    leaf = Rect(
        "r",
        (at_ms(0), at_ms(100)),
        20,
        10,
        "#ffffff",
        opacity=alpha,
        transform=Transform(
            position=curve((100, 100), (tween(at_ms(0), at_ms(100), (100, 100), (200, 100)),))
        ),
    )
    scene = validate_draw_scene(
        Scene(
            "product",
            Canvas(960, 540),
            (Group("g", (at_ms(0), at_ms(100)), (leaf,), opacity=alpha),),
            compositing_profile="encoded_srgb_source_over_v1",
        )
        .lower()
        .to_dict()
    )
    with pytest.raises(DrawOsuUnsupported, match="Animated opacity products"):
        MotionProof(json.loads(scene.plan)).prove(scene.rects[0])


@pytest.mark.parametrize("alpha", [255, 128])
@pytest.mark.parametrize("size", [(8, 4), (61, 19), (1, 19), (19, 1)])
def test_image_keeps_exact_captured_png_and_physical_dimensions(
    tmp_path: Path, alpha: int, size: tuple[int, ...]
) -> None:
    import hashlib
    import io

    from PIL import Image as PillowImage

    from beatwright.author import Image
    from beatwright.runtime.scene import ImageAsset

    buffer = io.BytesIO()
    width, height = size
    PillowImage.new("RGBA", size, (30, 80, 120, alpha)).save(buffer, format="PNG")
    data = buffer.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    directory = tmp_path / ".cache" / "assets"
    directory.mkdir(parents=True)
    (directory / f"{digest}.png").write_bytes(data)
    asset = ImageAsset("sha256:" + digest, digest, *size)
    x, y = 320 + width % 2 / 2, 184 + height % 2 / 2
    leaf = Image(
        "im",
        (at_ms(0), at_ms(100)),
        width,
        height,
        asset.source_ref,
        tint=srgb("#80ffff"),
        transform=Transform(position=curve((x, y), (step(at_ms(50), (x + 9, y + 9)),))),
    )
    scene = validate_draw_scene(
        Scene("image", Canvas(960, 540), (leaf,), compositing_profile="encoded_srgb_source_over_v1")
        .lower(asset_resolver=lambda ref: asset)
        .to_dict()
    )
    if alpha != 255:
        from beatwright.targets.osu.motion import ImageAppearanceUnsupported

        facts = {}
        for pixels in (width * height, 0):
            with pytest.raises(
                ImageAppearanceUnsupported, match="opaque captured pixels"
            ) as refused:
                emit_direct_leaf(
                    scene,
                    scene.rects[0],
                    {"canvas": {"width": 960, "height": 540}},
                    directory=tmp_path,
                    asset_facts=facts,
                )
            assert refused.value.source_inspection_pixels == pixels
        return
    facts = {}
    lines, assets, _, metadata = emit_direct_leaf(
        scene,
        scene.rects[0],
        {"canvas": {"width": 960, "height": 540}},
        directory=tmp_path,
        asset_facts=facts,
    )
    assert metadata["image_appearance"] == "opaque_held_pixel_aligned_1to1_v2"
    assert metadata["image_alpha_inspection_pixels"] == width * height
    _, _, _, again = emit_direct_leaf(
        scene,
        scene.rects[0],
        {"canvas": {"width": 960, "height": 540}},
        directory=tmp_path,
        asset_facts=facts,
    )
    assert again["image_alpha_inspection_pixels"] == 0
    assert again["image_alpha_inspection_cached"]
    assert list(assets.values()) == [data]
    assert any("_C,0,0,0,128,255,255" in line for line in lines)
    vector = next(line for line in lines if "_V," in line).split(",")
    assert [float(v) for v in vector[-2:]] == pytest.approx([8 / 9, 8 / 9])


def test_subpixel_canvas_clearance_uses_shared_one_stage_pixel_guard() -> None:
    from beatwright.targets.osu.motion import inside_canvas

    scene = make_scene(
        position=curve((10.5, 100), (tween(at_ms(0), at_ms(100), (10.5, 100), (20, 100)),))
    )
    proof = MotionProof(json.loads(scene.plan)).prove(scene.rects[0])
    projection = {
        "source_width": 960,
        "source_height": 540,
        "scale": 1,
        "offset_x": 0,
        "offset_y": 0,
    }
    assert proof.logical_bounds[0] > 0
    assert not inside_canvas(scene, proof, projection)
    with pytest.raises(DrawOsuUnsupported, match="guarded swept support"):
        emit_direct_leaf(scene, scene.rects[0], projection, proof=proof)


def test_native_ordered_zero_pivot_components_match_interior_commands() -> None:
    from beatwright.runtime.scene import open_native

    scene = make_scene(scale=(2, 3))
    proof = MotionProof(json.loads(scene.plan)).prove(scene.rects[0])
    session = open_native(scene)
    try:
        for at in (0, 1, 25, 50, 99):
            matrix = session.sample(at)["drawables"][0]["map"]
            assert abs(matrix["tx"] - (100 + at)) <= proof.numerical_error[0]
            assert abs(matrix["ty"] - (100 + at / 2)) <= proof.numerical_error[1]
            assert (matrix["a"], matrix["b"], matrix["c"], matrix["d"]) == (2, 0, 0, 3)
    finally:
        session.close()


@pytest.mark.parametrize(
    "case", ["continuous", "fractional_step", "resized", "fade", "extent_mismatch"]
)
def test_unqualified_image_filtering_and_transparency_refuse(case: str) -> None:
    from beatwright.author import Image
    from beatwright.runtime.scene import ImageAsset

    asset = ImageAsset("sha256:" + "a" * 64, "b" * 64, 7 if case == "extent_mismatch" else 8, 4)
    position = curve((100, 100), (step(at_ms(50), (104, 100)),))
    if case == "continuous":
        position = curve((100, 100), (tween(at_ms(0), at_ms(100), (100, 100), (104, 100)),))
    if case == "fractional_step":
        position = curve((100.25, 100), (step(at_ms(50), (104, 100)),))
    leaf = Image(
        "im",
        (at_ms(0), at_ms(100)),
        16 if case == "resized" else 8,
        4,
        asset.source_ref,
        opacity=0.5 if case == "fade" else 1,
        transform=Transform(position=position),
    )
    scene = validate_draw_scene(
        Scene("image", Canvas(960, 540), (leaf,), compositing_profile="encoded_srgb_source_over_v1")
        .lower(asset_resolver=lambda ref: asset)
        .to_dict()
    )
    with pytest.raises(
        DrawOsuUnsupported,
        match=r"final opacity|image fractional filtering appearance is unqualified",
    ):
        emit_direct_leaf(scene, scene.rects[0], {"canvas": {"width": 960, "height": 540}})
