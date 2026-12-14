"""Known output assets must fit before any static raster work can begin."""

from __future__ import annotations

import io
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image
from pytest import MonkeyPatch

from beatwright.author import Canvas, Rect, Scene, Transform, at_ms
from beatwright.runtime.scene import validate_draw_scene
from beatwright.targets.osu.bake import OsuAssetBudget, PreparedOsuScene, admit_osu_plans
from beatwright.targets.osu.commands import DrawOsuUnsupported
from beatwright.targets.osu.scene_plan import OsuScenePlan, plan_osu_scene


def png(size: tuple[int, int], color: str) -> bytes:
    stream = io.BytesIO()
    Image.new("RGBA", size, color).save(stream, format="PNG")
    return stream.getvalue()


def plan() -> OsuScenePlan:
    scene = Scene(
        "direct",
        Canvas(960, 540),
        (
            Rect(
                "r",
                (at_ms(0), at_ms(100)),
                10,
                10,
                "#ffffff",
                transform=Transform(position=(480, 270)),
            ),
        ),
    ).lower()
    return plan_osu_scene(
        validate_draw_scene(scene.to_dict()), {"canvas": {"width": 960, "height": 540}}
    )


def test_known_direct_textures_exceeding_total_pixels_refuse_up_front() -> None:
    base = plan()
    assets = tuple(
        (f"sb/{index}.png", png((2048, 2048), color))
        for index, color in enumerate(("red", "blue", "green", "white"))
    )
    assets += (("sb/pixel.png", png((1, 1), "black")),)
    over = replace(base, operations=(replace(base.operations[0], assets=assets),))
    with pytest.raises(DrawOsuUnsupported, match="asset bound"):
        admit_osu_plans((over,))
    shared = replace(base, operations=(replace(base.operations[0], assets=assets[:1]),) * 4)
    report = admit_osu_plans((shared,))
    assert report["known_direct_asset_pixels"] == 2048**2
    assert report["known_direct_asset_bytes"] == len(assets[0][1])


def test_failed_incremental_output_does_not_consume_budget(monkeypatch: MonkeyPatch) -> None:
    import beatwright.targets.osu.bake as module

    monkeypatch.setattr(module, "MAX_ASSET_BYTES", 100)
    first = PreparedOsuScene((), (("sb/a.png", png((1, 1), "red")),), 1, ())
    second = PreparedOsuScene((), (("sb/b.png", png((1, 1), "blue")),), 2, ())
    budget = OsuAssetBudget()
    before = budget.admit(first)
    with pytest.raises(DrawOsuUnsupported, match="encoded"):
        budget.admit(second)
    assert budget.report() == before
    assert tuple(budget.assets) == ("sb/a.png",)
    budget.admit(first)
    assert budget.report()["asset_bytes"] == before["asset_bytes"]


def test_direct_payloads_share_storage_across_plans_and_prepared_scenes(tmp_path: Path) -> None:
    from beatwright.runtime.resources import validate_scene_set
    from beatwright.targets.osu.planning import plan_draw_set, prepare_draw_set

    first = (
        Scene(
            "first",
            Canvas(960, 540),
            (
                Rect(
                    "r",
                    (at_ms(0), at_ms(100)),
                    10,
                    10,
                    "#ffffff",
                    transform=Transform(position=(480, 270)),
                ),
            ),
        )
        .lower()
        .to_dict()
    )
    second = (
        Scene(
            "second",
            Canvas(960, 540),
            (
                Rect(
                    "r",
                    (at_ms(0), at_ms(100)),
                    10,
                    10,
                    "#ffffff",
                    transform=Transform(position=(480, 270)),
                ),
            ),
        )
        .lower()
        .to_dict()
    )
    resources = validate_scene_set({"first": first, "second": second})
    project = {"canvas": {"width": 960, "height": 540}}
    plans, report = plan_draw_set(resources, project, directory=tmp_path)
    assert report["ready"]
    assert plans[0].operations[0].assets[0][1] is plans[1].operations[0].assets[0][1]
    prepared, report = prepare_draw_set(resources, project, directory=tmp_path)
    assert prepared[0].assets[0][1] is prepared[1].assets[0][1]
    assert report["prepared_costs"]["asset_count"] == 1
