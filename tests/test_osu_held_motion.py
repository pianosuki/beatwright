"""Frozen held-motion proof ownership and preflight limits."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
from pytest import MonkeyPatch

from beatwright.targets.osu import group_motion as draw_osu_group_motion
from beatwright.targets.osu.commands import DrawOsuUnsupported
from beatwright.targets.osu.group_motion import check_reference_frame
from beatwright.targets.osu.planning import _compile_set, prepare_draw_set
from beatwright.targets.osu.set_plan import OsuSetPlan
from test_motion_boundaries import PROJECT, lower, make_group, resources


def compiled(tmp_path: Path) -> OsuSetPlan:
    return _compile_set(
        resources(lower(make_group())), PROJECT, directory=tmp_path, allow_static_bake=True
    )


def test_classification_and_execution_share_the_frozen_motion_proof(tmp_path: Path) -> None:
    plan = compiled(tmp_path)
    assert plan.issue is None
    motion = plan.units[0].motion
    assert motion is not None
    assert plan.slots[0].scene_plan.operations[0].motion is motion
    assert plan.units[0].interior
    assert len(motion.poses) == 3
    with pytest.raises(FrozenInstanceError):
        motion.start = 100
    operation = plan.slots[0].scene_plan.operations[0]
    assert (
        operation.to_dict(plan.scenes[0].scene)["proof"]
        == "held_translation_with_constant_residual_appearance"
    )
    assert plan.estimates[0].commands == 7
    assert plan.costs and dict(plan.costs)["capture_scene_samples"] == 1


def test_pose_work_refuses_before_any_sample(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(draw_osu_group_motion, "MAX_MOTION_PROOF_WORK", 1)
    with pytest.raises(DrawOsuUnsupported, match="proof work"):
        prepare_draw_set(
            resources(lower(make_group())),
            PROJECT,
            directory=tmp_path,
            allow_static_bake=True,
            sample=lambda *_: pytest.fail("sampled after held-pose work refusal"),
        )


def test_native_witness_must_match_proved_reference_registration(tmp_path: Path) -> None:
    plan = compiled(tmp_path)
    motion = plan.units[0].motion
    scene = plan.scenes[0].scene
    rows = []
    for index, x, y in motion.reference_centers:
        rows.append(
            {
                "id": scene.rects[index].id,
                "map": {"a": 1, "b": 0, "c": 0, "d": 1, "tx": float(x), "ty": float(y)},
            }
        )
    check_reference_frame(motion, scene, {"drawables": rows})
    rows[-1]["map"]["tx"] += 1 / 16
    with pytest.raises(DrawOsuUnsupported, match="native reference differs"):
        check_reference_frame(motion, scene, {"drawables": rows})


@pytest.mark.parametrize("alpha", [128, 255])
def test_compilation_shares_image_inspection_and_reports_attempts_on_refusal(
    tmp_path: Path, alpha: int
) -> None:
    import hashlib
    import io

    from PIL import Image as PillowImage

    from beatwright.author import Canvas, Image, Scene, Transform, at_ms, curve, srgb, step
    from beatwright.model.composition import ENCODED_PROFILE
    from beatwright.runtime.resources import validate_scene_set
    from beatwright.runtime.scene import ImageAsset
    from beatwright.targets.osu.planning import plan_draw_set

    stream = io.BytesIO()
    PillowImage.new("RGBA", (8, 4), (30, 80, 120, alpha)).save(stream, format="PNG")
    data = stream.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    asset = ImageAsset("sha256:" + digest, digest, 8, 4)
    cache = tmp_path / ".cache" / "assets"
    cache.mkdir(parents=True)
    (cache / f"{digest}.png").write_bytes(data)
    item = Image(
        "im",
        (at_ms(0), at_ms(100)),
        8,
        4,
        asset.source_ref,
        tint=srgb("#80ffff"),
        transform=Transform(position=curve((100, 100), (step(at_ms(50), (104, 100)),))),
    )
    documents = {
        name: Scene(name, Canvas(960, 540), (item,), compositing_profile=ENCODED_PROFILE)
        .lower(asset_resolver=lambda _: asset)
        .to_dict()
        for name in ("back", "front")
    }
    plans, report = plan_draw_set(
        validate_scene_set(documents), {"canvas": {"width": 960, "height": 540}}, directory=tmp_path
    )
    assert report["source_image_alpha_inspection_pixels"] == 32
    assert [p.operations[0].source_inspection_pixels for p in plans] == [32, 0]
    assert report["ready"] is (alpha == 255)
    if alpha == 255:
        assert report["estimated_costs"]["source_image_alpha_inspection_pixels"] == 32
        assert all(
            p.operations[0].motion.image_appearance == "opaque_held_pixel_aligned_1to1_v2"
            for p in plans
        )
    else:
        assert all(p.operations[0].classification == "unsupported" for p in plans)


def test_orthogonal_parent_and_child_motion_keeps_one_direct_leaf(tmp_path: Path) -> None:
    import os

    from beatwright.author import Canvas, Group, Rect, Scene, Transform, at_ms, curve, tween
    from beatwright.model.composition import ENCODED_PROFILE
    from beatwright.runtime.resources import validate_scene_set
    from beatwright.runtime.scene import open_native
    from beatwright.targets.osu.planning import plan_draw_set

    window = (at_ms(0), at_ms(100))
    leaf = Rect(
        "r",
        window,
        20,
        10,
        "#804020",
        transform=Transform(
            position=curve((0, 0), (tween(*window, (0, 0), (0, 100)),)),
        ),
    )
    group = Group(
        "parent",
        window,
        (leaf,),
        transform=Transform(
            position=curve((100, 100), (tween(*window, (100, 100), (200, 100)),)),
        ),
    )
    held = validate_scene_set(
        {
            "orthogonal": Scene(
                "orthogonal", Canvas(960, 540), (group,), compositing_profile=ENCODED_PROFILE
            )
            .lower()
            .to_dict()
        }
    )
    plans, report = plan_draw_set(
        held, {"canvas": {"width": 960, "height": 540}}, directory=tmp_path
    )
    assert report["ready"], report["issue"]
    operation = plans[0].operations[0]
    assert operation.classification == "direct"
    assert operation.motion.x.segments == operation.motion.y.segments == ((0, 100, 100, 200),)
    if os.environ.get("BEATWRIGHT_ENGINE_BUNDLE"):
        with open_native(plans[0].scene) as native:
            for at in (0, 25, 50, 99):
                matrix = native.sample(at)["drawables"][0]["map"]
                assert matrix["tx"] == matrix["ty"] == 100 + at
