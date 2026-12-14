"""Independent cropped-clock, resource and content-identity challenges."""

from __future__ import annotations

import io
from fractions import Fraction
from pathlib import Path

import pytest
from PIL import Image
from pytest import MonkeyPatch

from beatwright.author import (
    Canvas,
    CanvasRect,
    Group,
    Isolation,
    Rect,
    Scene,
    Transform,
    at_ms,
    curve,
    srgb,
    step,
    tween,
)
from beatwright.model import JsonObject
from beatwright.model.composition import ENCODED_PROFILE
from beatwright.model.temporal.clock import Instant
from beatwright.runtime.scene import open_native, validate_draw_scene
from beatwright.targets.osu.bake import admit_osu_plans, prepare_osu_scene
from beatwright.targets.osu.commands import DrawOsuUnsupported
from beatwright.targets.osu.readback import load_delivery, render_loaded_frame
from beatwright.targets.osu.scene_plan import OsuScenePlan, plan_osu_scene

PROJECT = {"canvas": {"width": 960, "height": 540}}


def window(start: int, end: int) -> tuple[Instant, Instant]:
    return at_ms(start), at_ms(end)


def leaf(name: str, start: int, end: int, **kwargs: object) -> Rect:
    return Rect(name, window(start, end), 40, 40, srgb("#ffffff", alpha=0.5), **kwargs)


def plan(group: Group) -> OsuScenePlan:
    scene = Scene("audit", Canvas(960, 540), (group,), compositing_profile=ENCODED_PROFILE)
    return plan_osu_scene(validate_draw_scene(scene.lower().to_dict()), PROJECT)


def shared_parent(*children: Rect) -> Group:
    opacity = curve(
        0,
        (tween(at_ms(110), at_ms(120), 0, 0.6), tween(at_ms(130), at_ms(150), 0.8, 0.4)),
    )
    return Group(
        "parent", window(100, 180), children, Transform(position=(100, 100)), opacity=opacity
    )


def test_crop_inside_shared_parent_tween_refuses_only_that_child() -> None:
    target = plan(shared_parent(leaf("cut", 111, 125), leaf("whole", 130, 160)))
    cut, whole = target.operations
    assert cut.classification == "unsupported" and "tween interior" in cut.reason
    assert whole.classification == "bounded_raster_bake"
    assert whole.outer_opacity.track.segments == ((0, 20, 0.8, 0.4),)
    with pytest.raises(DrawOsuUnsupported, match="cut"):
        admit_osu_plans([target], allow_static_bake=True)


def test_synchronized_nested_pass_flash_refuses_even_when_coverage_is_identical() -> None:
    flash = curve(0, (step(at_ms(112), 1), step(at_ms(113), 0)))
    bounds = CanvasRect(0, 0, 200, 200)
    inner = Group(
        "inner", window(100, 180), (leaf("ink", 100, 180),), isolation=Isolation(bounds, flash)
    )
    outer = Group("outer", window(100, 180), (inner,), isolation=Isolation(bounds, flash))
    target = plan(outer)
    (op,) = target.operations
    assert op.classification == "unsupported" and "inner" in op.reason
    assert len(target.to_dict()["passes"]) == 2


def test_cropped_siblings_share_png_but_keep_local_fades_and_exact_budget(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    import beatwright.targets.osu.bake as adapter

    target = plan(shared_parent(leaf("first", 110, 130), leaf("second", 130, 160)))
    admission = admit_osu_plans([target], allow_static_bake=True)
    session = open_native(target.scene)
    samples = []

    def sample(t: Fraction) -> JsonObject:
        samples.append(t)
        return session.sample(t)

    try:
        prepared = prepare_osu_scene(target, PROJECT, directory=tmp_path, sample=sample)
    finally:
        session.close()
    assert samples == [110, 130]
    assert len(prepared.assets) == 1 and len(prepared.bakes) == 2
    assert [b["source_path"] for b in prepared.bakes] == [["parent", "first"], ["parent", "second"]]
    path, data = prepared.assets[0]
    assert all(b["asset"] == path and b["crop"] == [80, 80, 120, 120] for b in prepared.bakes)
    with Image.open(io.BytesIO(data)) as image:
        assert image.getpixel((20, 20)) == (255, 255, 255, 128)
    (tmp_path / "sb").mkdir()
    (tmp_path / path).write_bytes(data)
    (tmp_path / "main.osb").write_text("\n".join(("[Events]", *prepared.lines)))
    sprites, textures = load_delivery(tmp_path)
    assert len(sprites) == 2
    for sprite in sprites:
        fade_starts = [command[1] for command in sprite["commands"] if command[0] == "F"]
        assert fade_starts == sorted(set(fade_starts))
    actual_commands = sum(len(s["commands"]) for s in sprites)
    assert prepared.command_count == admission["commands_upper_bound"] == actual_commands
    monkeypatch.setattr(adapter, "MAX_DIRECT_COMMANDS", actual_commands)
    admit_osu_plans([target], allow_static_bake=True)
    monkeypatch.setattr(adapter, "MAX_DIRECT_COMMANDS", actual_commands - 1)
    with pytest.raises(DrawOsuUnsupported, match="commands"):
        admit_osu_plans([target], allow_static_bake=True)
    for t in range(109, 162):
        fade = 0
        if 110 <= t < 130:
            fade = min(0.6, (t - 110) * 0.06)
        elif 130 <= t < 160:
            fade = max(0.4, 0.8 - (t - 130) * 0.02)
        pixel = render_loaded_frame(sprites, textures, t).getpixel((100, 100))
        expected = [round(base + (255 - base) * fade * 0.5) for base in (12, 21, 32)]
        assert max(abs(actual - ref) for actual, ref in zip(pixel[:3], expected, strict=True)) <= 1
