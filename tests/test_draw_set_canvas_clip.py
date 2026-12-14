"""Set-level canvas clip admission and source mapping."""

from __future__ import annotations

from pathlib import Path

import pytest
from pytest import MonkeyPatch

from beatwright.author import Canvas, Curve, Rect, Scene, Transform, at_ms, curve, srgb, step
from beatwright.model.composition import ENCODED_PROFILE
from beatwright.runtime.resources import ValidatedSceneSet
from beatwright.runtime.scene import ValidatedDrawScene, validate_draw_scene
from beatwright.targets.osu.commands import DrawOsuUnsupported
from beatwright.targets.osu.planning import plan_draw_set, prepare_draw_set


def _scene(name: str, *, end: int = 110, opacity: Curve | int = 1) -> ValidatedDrawScene:
    leaf = Rect(
        "shared",
        (at_ms(10), at_ms(end)),
        40,
        40,
        srgb("#ff0000"),
        transform=Transform(position=(10, 10)),
        opacity=opacity,
    )
    return validate_draw_scene(
        Scene(name, Canvas(127, 129), (leaf,), compositing_profile=ENCODED_PROFILE)
        .lower()
        .to_dict()
    )


def _resources(*scenes: ValidatedDrawScene) -> ValidatedSceneSet:
    return ValidatedSceneSet(draws={scene.id: scene for scene in scenes}, assets={}, sources={})


def test_scope_mapping_and_costs_before_sampling(tmp_path: Path) -> None:
    resources = _resources(_scene("one"), _scene("two"))
    project = {"canvas": {"width": 127, "height": 129}}
    plans, report = plan_draw_set(resources, project, directory=tmp_path, allow_static_bake=True)
    assert report["ready"] and len(plans) == 2
    assert report["estimated_costs"]["static_bakes"] == 1
    assert report["estimated_costs"]["commands_upper_bound"] == 5
    receipt = report["outputs"][0]
    assert receipt["source_scene_ids"] == ["one", "two"]
    assert [m["scene_id"] for m in receipt["members"]] == ["one", "two"]
    assert [m["id"] for m in receipt["members"]] == ["shared", "shared"]


def test_different_static_windows_have_exact_states_but_fades_refuse(tmp_path: Path) -> None:
    project = {"canvas": {"width": 127, "height": 129}}
    resources = _resources(_scene("one"), _scene("two", end=109))
    _, report = plan_draw_set(resources, project, directory=tmp_path, allow_static_bake=True)
    assert report["ready"]
    assert report["estimated_costs"]["scope_captures"] == 2
    assert report["estimated_costs"]["scope_visible_runs"] == 2
    fade = curve(0, (step(at_ms(50), 1),))
    resources = _resources(_scene("one"), _scene("two", opacity=fade))
    _, report = plan_draw_set(resources, project, directory=tmp_path, allow_static_bake=True)
    assert not report["ready"] and "varying" in report["issue"]
    with pytest.raises(DrawOsuUnsupported, match="varying"):
        prepare_draw_set(
            resources,
            project,
            directory=tmp_path,
            allow_static_bake=True,
            sample=lambda *_: pytest.fail("sampled before refusal"),
        )


def test_scope_work_refusal_precedes_sampling(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    import beatwright.targets.osu.clip as clip

    resources = _resources(_scene("one"), _scene("two"))
    project = {"canvas": {"width": 127, "height": 129}}
    _, report = plan_draw_set(resources, project, directory=tmp_path, allow_static_bake=True)
    monkeypatch.setattr(
        clip,
        "MAX_PASS_WORK_PIXELS",
        report["estimated_costs"]["raster_work_pixels_upper_bound"] - 1,
    )
    with pytest.raises(DrawOsuUnsupported, match="work"):
        prepare_draw_set(
            resources,
            project,
            directory=tmp_path,
            allow_static_bake=True,
            sample=lambda *_: pytest.fail("sampled before refusal"),
        )


def test_integer_viewport_retains_independent_windows(tmp_path: Path) -> None:
    def scene(name: str, end: int) -> ValidatedDrawScene:
        leaf = Rect(
            "leaf",
            (at_ms(10), at_ms(end)),
            40,
            40,
            srgb("#ff0000"),
            transform=Transform(position=(10, 10)),
        )
        return validate_draw_scene(
            Scene(name, Canvas(960, 540), (leaf,), compositing_profile=ENCODED_PROFILE)
            .lower()
            .to_dict()
        )

    resources = _resources(scene("one", 110), scene("two", 109))
    project = {"canvas": {"width": 960, "height": 540}}
    _, report = plan_draw_set(resources, project, directory=tmp_path, allow_static_bake=True)
    assert report["ready"]
    assert report["estimated_costs"]["static_bakes"] == 2
    assert [output["source_scene_ids"] for output in report["outputs"]] == [["one"], ["two"]]
