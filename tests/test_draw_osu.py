"""Direct graph proof and storyboard commands for the shared-engine Rect slice."""

from __future__ import annotations

import importlib.util
import json
from dataclasses import replace
from pathlib import Path
from types import ModuleType

import pytest

from beatwright.model import JsonObject
from beatwright.model.affine import Point, Space
from beatwright.model.curves import Curve, Ease, Scalar, Step, Tween, Vec2
from beatwright.model.ir.clocks import ClockView, PlacedBinding, Placement
from beatwright.model.ir.curves import CurveEntry
from beatwright.model.ir.signals import (
    BindingRead,
    Constant,
    EvaluationProgram,
    Kind,
    Ref,
    Signal,
    Spatial,
)
from beatwright.model.temporal import ClipClock, ClockDomain, Unit, at_ms, ms
from beatwright.runtime.scene import DrawScene, Rect
from beatwright.targets.osu.commands import DrawOsuUnsupported, plan_draw_osu
from beatwright.targets.osu.readback import _track, read_osb, render_osb_frame
from beatwright.targets.osu.sections import TAIL, require_closing


def _example() -> ModuleType:
    path = Path(__file__).resolve().parents[1] / "tests/fixtures/scene-programs/scenes/main.py"
    spec = importlib.util.spec_from_file_location("shared_engine_example_osu", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _project() -> JsonObject:
    return {"canvas": {"width": 960, "height": 540}}


def _read(lines: list[str], tmp_path: Path) -> list[JsonObject]:
    path = tmp_path / "test.osb"
    path.write_text("[Events]\n" + "\n".join(lines) + "\n" + "\n".join(TAIL) + "\n")
    return read_osb(path)


def test_linear_example_emits_direct_commands_and_bounded_rect(tmp_path: Path) -> None:
    scene = _example().make_scene()
    lines, assets, count = plan_draw_osu(scene.to_dict(), _project())
    assert count == len(lines) - 1
    assert len(assets) == 1
    sprite = _read(lines, tmp_path)[0]
    assert _track(sprite, "MX", 1000, (sprite["x"],))[0] == pytest.approx(320)
    assert _track(sprite, "MY", 1000, (sprite["y"],))[0] == pytest.approx(240)
    assert _track(sprite, "F", 1000, (1,))[0] == pytest.approx(0.5)
    assert _track(sprite, "F", 2000, (1,))[0] == 0
    assert any(line.startswith(" _V,") for line in lines)
    assert any(line.startswith(" _C,") for line in lines)


def test_nonlinear_refused_before_output_and_constant_center(tmp_path: Path) -> None:
    with pytest.raises(DrawOsuUnsupported, match="Nonlinear"):
        plan_draw_osu(_example().make_scene(Ease.OUT_QUAD).to_dict(), _project())
    canvas = Space("canvas")
    program = EvaluationProgram(
        "constant",
        spaces=(canvas,),
        signals=(
            Signal("point", Constant(Point(480, 270, canvas))),
            Signal("alpha", Constant(Scalar(0.75))),
        ),
    )
    scene = DrawScene(
        program,
        "constant",
        "Constant",
        canvas,
        960,
        540,
        100,
        200,
        (Rect("r", Ref("point"), Ref("alpha"), 90, 45, "#aabbcc"),),
    )
    lines, _, _ = plan_draw_osu(scene.to_dict(), _project())
    sprite = _read(lines, tmp_path)[0]
    assert _track(sprite, "F", 99, (1,))[0] == 0
    assert _track(sprite, "F", 100, (1,))[0] == 0.75
    assert _track(sprite, "F", 200, (1,))[0] == 0


def test_step_curve_has_instantaneous_direct_command(tmp_path: Path) -> None:
    original = _example().make_scene()
    curves = tuple(
        replace(
            entry,
            definition=Curve(
                entry.definition.domain,
                Scalar(180),
                (Step(entry.definition.domain.at(500), Scalar(600)),),
            ),
        )
        if entry.id == "x"
        else entry
        for entry in original.program.curves
    )
    program = replace(original.program, curves=curves)
    scene = DrawScene(
        program,
        original.id,
        original.name,
        original.canvas,
        original.canvas_width,
        original.canvas_height,
        original.start_ms,
        original.end_ms,
        original.rects,
    )
    lines, _, _ = plan_draw_osu(scene.to_dict(), _project())
    sprite = _read(lines, tmp_path)[0]
    assert _track(sprite, "MX", 499, (sprite["x"],))[0] == pytest.approx(
        320 + (180 - 480) * 480 / 540
    )
    assert _track(sprite, "MX", 500, (sprite["x"],))[0] == pytest.approx(
        320 + (600 - 480) * 480 / 540
    )


def test_proof_rejects_unbounded_motion_and_tampered_plan() -> None:
    scene = _example().make_scene()
    data = scene.to_dict()
    data["drawables"][0]["width"] = 2000
    with pytest.raises(ValueError):
        plan_draw_osu(data, _project())
    data = scene.to_dict()
    plan = json.loads(data["plan"])
    plan["curves"][0]["tweens"][0]["ease"] = "out_quad_v1"
    data["plan"] = json.dumps(plan)
    with pytest.raises(ValueError):
        plan_draw_osu(data, _project())


def test_build_osu_uses_direct_branch_and_existing_package_writer(tmp_path: Path) -> None:
    from beatwright.compiler.config import configure_scenes
    from beatwright.project import init_project
    from beatwright.targets.osu.export import build_osu

    source = tmp_path / "project"
    init_project(source, "Direct delivery")
    (source / "scenes/main.py").write_text(
        """from beatwright.author import Scene, Rect, Transform, at_ms

def build(ctx):
    return Scene("direct", ctx.canvas, (
        Rect("accent", (at_ms(0), at_ms(2000)), 80, 60, "#4488ff",
             transform=Transform(position=(480, 270))),
    ))
"""
    )
    configure_scenes(source, 0, ["scenes.main"])
    output = tmp_path / "delivery"
    result = build_osu(source, output, "direct", allow_static_bake=False)
    assert result["commands_by_scene"]["direct"] > 0
    assert result["target_plan"]["ready"]
    assert len(read_osb(output / "direct.osb")) == 1
    assert (output / "manifest.json").is_file()
    assert render_osb_frame(output, 1000).getpixel((480, 270)) != (12, 21, 32, 255)
    assert render_osb_frame(output, 2000).getpixel((480, 270)) == (12, 21, 32, 255)


def _vector_scene(*, steps: bool = False, ease: Ease = Ease.LINEAR) -> DrawScene:
    source = ClockDomain("source", Unit.MILLISECONDS)
    local = ClockDomain("local", Unit.MILLISECONDS)
    canvas = Space("canvas")
    segments = (
        (Step(source.at(500), Vec2(600, 320)),)
        if steps
        else (Tween(source.at(0), source.at(2000), Vec2(180, 220), Vec2(780, 320), ease),)
    )
    program = EvaluationProgram(
        "vector",
        domains=(source, local),
        curves=(CurveEntry("position", Curve(source, Vec2(180, 220), segments)),),
        views=(ClockView("view", "source", "local", ClipClock(ms(2000))),),
        placements=(Placement("placed", "view", at_ms(800)),),
        bindings=(PlacedBinding("position", "position", "placed"),),
        spaces=(canvas,),
        signals=(
            Signal("xy", BindingRead("position")),
            Signal("center", Spatial(Ref("xy"), "canvas", Kind.POINT)),
            Signal("alpha", Constant(Scalar(1))),
        ),
    )
    return DrawScene(
        program,
        "vector",
        "Vector curve",
        canvas,
        960,
        540,
        800,
        2800,
        (Rect("r", Ref("center"), Ref("alpha"), 108, 54, "#2c84d8"),),
    )


@pytest.mark.parametrize("steps", [False, True])
def test_vec2_binding_direct_readback_at_every_integer_time(tmp_path: Path, steps: bool) -> None:
    scene = _vector_scene(steps=steps)
    lines, _, _ = plan_draw_osu(scene.to_dict(), _project())
    sprite = _read(lines, tmp_path)[0]
    for time in range(800, 2800):
        if steps:
            x, y = (180, 220) if time < 1300 else (600, 320)
        else:
            progress = (time - 800) / 2000
            x, y = 180 + 600 * progress, 220 + 100 * progress
        assert _track(sprite, "MX", time, (sprite["x"],))[0] == pytest.approx(
            320 + (x - 480) * 480 / 540
        )
        assert _track(sprite, "MY", time, (sprite["y"],))[0] == pytest.approx(y * 480 / 540)
    assert _track(sprite, "F", 799, (1,))[0] == 0
    assert _track(sprite, "F", 2800, (1,))[0] == 0


def test_vec2_curve_does_not_make_nonlinear_export_direct() -> None:
    with pytest.raises(DrawOsuUnsupported, match="Nonlinear"):
        plan_draw_osu(_vector_scene(ease=Ease.OUT_QUAD).to_dict(), _project())


def test_reused_clips_emit_independent_sprite_windows(tmp_path: Path) -> None:
    path = Path(__file__).resolve().parents[1] / "tests/fixtures/scene-programs/scenes/clips.py"
    spec = importlib.util.spec_from_file_location("clip_example", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    scene = module.make_scene().lower()
    lines, _, _ = plan_draw_osu(scene.to_dict(), _project())
    sprites = _read(lines, tmp_path)
    assert len(sprites) == 4
    for time in range(2501):
        active = [i for i, sprite in enumerate(sprites) if _track(sprite, "F", time, (1,))[0] > 0]
        expected = []
        for index, origin in ((0, 0), (2, 1500)):
            if origin < time < origin + 1000:
                expected.append(index)
            if origin + 250 <= time < origin + 750:
                expected.append(index + 1)
        assert active == expected


def test_clip_cut_preserves_preview_progress_but_refuses_unproven_direct_tween() -> None:
    from beatwright.author import Canvas, Clip, Rect, Scene, Transform, at_ms, curve, lms, ms, tween

    moving = Rect(
        "cut",
        (lms(250), lms(750)),
        20,
        10,
        "#112233",
        Transform(curve((180, 270), (tween(lms(0), lms(1000), (180, 270), (780, 270)),))),
    )
    scene = Scene(
        "cut", Canvas(960, 540), (Clip(ms(1000), (moving,)).place(id="first", at=at_ms(1000)),)
    ).lower()
    root = scene.rects[0].center_ref
    assert scene.program.prepare().at(1250, outputs=(root,))[root.id].x == 330
    with pytest.raises(DrawOsuUnsupported, match="tween interior"):
        plan_draw_osu(scene.to_dict(), _project())


def test_storyboard_writers_close_with_a_layer_marker() -> None:
    require_closing("\n".join(["[Events]", *TAIL, ""]))
    with pytest.raises(ValueError, match="layer marker"):
        require_closing("[Events]\n F,0,0,0,1\n")
