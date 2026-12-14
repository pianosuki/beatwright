"""Refusals name the field, the drawable and the numbers the author can act on."""

from __future__ import annotations

import pytest

from beatwright.author import (
    Canvas,
    Clip,
    Image,
    Rect,
    Scene,
    Transform,
    at_ms,
    curve,
    lms,
    ms,
    step,
    tween,
)


def test_a_scalar_scale_is_uniform_as_a_constant_and_as_a_curve() -> None:
    constant = Transform(scale=1.6)
    assert constant.scale == (1.6, 1.6)
    grown = Transform(scale=curve(2.0, (tween(at_ms(0), at_ms(100), 2.0, 3.0),)))
    assert grown.scale.default == (2.0, 2.0)
    assert grown.scale.segments[0].from_value == (2.0, 2.0)
    assert grown.scale.segments[0].to_value == (3.0, 3.0)
    stepped = Transform(scale=step(at_ms(50), 0.5))
    assert stepped.scale.default == (0.5, 0.5)
    assert stepped.scale.segments[0].value == (0.5, 0.5)


def test_a_vector_refusal_names_its_field() -> None:
    with pytest.raises(TypeError, match="Transform scale requires a two-number tuple"):
        Transform(scale=(1.6,))
    with pytest.raises(TypeError, match="Transform pivot requires a two-number tuple"):
        Transform(pivot=5)
    with pytest.raises(TypeError, match="Transform shear x must be a finite number"):
        Transform(shear=("left", 0))
    with pytest.raises(TypeError, match="Transform rotation requires deg"):
        Transform(rotation=90)


def test_an_opacity_curve_refusal_names_the_property() -> None:
    with pytest.raises(ValueError, match="Image opacity curve endpoints must be in"):
        Image(
            "word",
            (at_ms(0), at_ms(100)),
            32,
            32,
            "sha256:" + "a" * 64,
            opacity=curve(0, (tween(at_ms(0), at_ms(10), 0, 2),)),
        )


def test_a_timeline_window_before_zero_is_refused_at_compile() -> None:
    from beatwright.compiler.timeline import TimelineCompileError, sweep_peak

    with pytest.raises(TimelineCompileError, match="'ring' starts at -200 ms"):
        sweep_peak((Image("ring", (at_ms(-200), at_ms(500)), 64, 64, "sha256:" + "a" * 64),))


def test_a_window_before_zero_still_reaches_the_scene_path() -> None:
    # Timeline delivery requires a zero start. Direct scene rendering accepts
    # any start time.
    lowered = Scene(
        "early",
        Canvas(320, 180),
        (Rect("ring", (at_ms(-3), at_ms(50)), 20, 10, "#123456"),),
    ).lower()
    assert lowered.rects[0].exact_window[0] == -3


def test_local_windows_may_start_before_their_clip_origin() -> None:
    # lms() offsets the clip's local clock independently of the project's fixed zero.
    art = Rect("ring", (lms(-200), lms(500)), 64, 64, "#123456")
    lowered = Scene(
        "local",
        Canvas(320, 180),
        (Clip(ms(100), (art,)).place(id="take", at=at_ms(0)),),
    ).lower()
    # Authoring accepts the drawable because the clip limits it to its own window.
    assert lowered.rects[0].exact_window == (0, 100)


def test_a_writer_conflict_names_the_drawable_kind_and_the_author_times() -> None:
    from beatwright.author import Group

    art = Rect(
        "pulse",
        (lms(0), lms(100)),
        20,
        10,
        "#112233",
        opacity=curve(0, (tween(lms(100), lms(160), 0, 1), step(lms(150), 0))),
    )
    scene = Scene(
        "twice",
        Canvas(320, 180),
        (
            Clip(ms(100), (Group("arm", (lms(0), lms(100)), (art,), Transform(), 0.5),)).place(
                id="take", at=at_ms(1000)
            ),
        ),
    )
    with pytest.raises(ValueError) as conflict:
        scene.lower()
    message = str(conflict.value)
    # The clip names every ancestor it nests inside.
    assert "Rect ('take', 'arm', 'pulse') opacity: Overlapping property writers" in message
    # The curve lives on the clip's clock, so the values are the lms() values.
    assert "clip_ms 100" in message
    assert "clip_ms 150" in message
    assert "at_ms" not in message


def test_a_global_writer_conflict_says_the_project_times() -> None:
    overlap = curve(0, (tween(at_ms(1100), at_ms(1160), 0, 1), step(at_ms(1150), 0)))
    art = Rect("pulse", (at_ms(1000), at_ms(1200)), 20, 10, "#112233", opacity=overlap)
    with pytest.raises(ValueError) as conflict:
        Scene("once", Canvas(320, 180), (art,)).lower()
    message = str(conflict.value)
    assert "Rect 'pulse' opacity: Overlapping property writers" in message
    assert "at_ms 1100" in message
    assert "at_ms 1150" in message
    assert "clip_ms" not in message


def test_exporting_a_resized_background_still_checks_scale_rounding() -> None:
    import json

    from beatwright.model.composition import ENCODED_PROFILE
    from beatwright.runtime.scene import ImageAsset, validate_draw_scene
    from beatwright.targets.osu.motion import MotionProof
    from beatwright.targets.osu.timeline import DrawOsuUnsupported, _sprite_commands

    digest = "a" * 64
    asset = ImageAsset("sha256:" + digest, digest, 960, 540)
    art = Image("sky", (at_ms(0), at_ms(200)), 960, 540, asset.source_ref)
    scene = Scene("sky", Canvas(960, 540), (art,), compositing_profile=ENCODED_PROFILE)
    checked = validate_draw_scene(scene.lower(asset_resolver=lambda _: asset).to_dict())
    proof = MotionProof(json.loads(checked.plan))
    _, lines, error, _ = _sprite_commands(proof, checked.rects[0])
    assert any(line.startswith(" V,0,0,0,0.88888") for line in lines)
    assert 0 < error < 0.001
    with pytest.raises(DrawOsuUnsupported, match=r"scale rounding dominates.*960x540"):
        _sprite_commands(
            proof, checked.rects[0], {"pixel_tolerance": 1e-9, "locked": True, "anchors_ms": []}
        )
