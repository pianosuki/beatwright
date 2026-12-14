"""Offline source preservation and native lowering, without song dependencies."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from pytest import MonkeyPatch

from beatwright.author import Canvas, Image, Scene
from beatwright.imports.storyboard import (
    EASINGS,
    MAX_SPRITES,
    WIDTHS,
    native_image,
    parse_storyboard,
)
from beatwright.model.composition import ENCODED_PROFILE
from beatwright.runtime.engine import native_module
from beatwright.runtime.scene import ImageAsset, validate_draw_scene
from beatwright.targets.osu.motion import MotionProof
from beatwright.targets.osu.readback import _track, read_osb
from beatwright.targets.osu.timeline import _sprite_commands

HEADER = b'[Events]\nSprite,Background,Centre,"sb/black.png",320,240\n'


def test_profile_and_converter_agree_on_supported_command_shapes(tmp_path: Path) -> None:
    # Exercise every command width and easing. The final key of each
    # shorthand command extends its lifetime beyond its written end.
    lines = [
        f" {code},{ease},0,500," + ",".join(["1"] * (width * 4))
        for code, width in WIDTHS.items()
        for ease in EASINGS
    ]
    data = (
        HEADER + "\n".join(lines).encode() + b'\nSprite,Foreground,Centre,"b",0,0\n F,0,1499,1500,1'
    )
    board = tmp_path / "test.osb"
    board.write_bytes(data)
    source = parse_storyboard(data)
    profile = native_module()._profile_storyboard(board)
    commands = [command for sprite in source.sprites for command in sprite.commands]
    assert profile["sha256"] == source.sha256
    assert profile["commands"] == len(commands)
    assert profile["segments"] == sum(c.segment_count for c in commands)
    assert profile["peak_sprites"] == {"value": 2, "at_ms": source.sprites[0].window[1] - 1}


def test_profile_can_exceed_the_unchanged_conversion_limit(tmp_path: Path) -> None:
    n = MAX_SPRITES + 1
    data = b"[Events]\n" + b'Sprite,Background,Centre,"a",0,0\n F,0,0,100,1\n' * n
    board = tmp_path / "large.osb"
    board.write_bytes(data)
    with pytest.raises(ValueError, match="sprites"):
        parse_storyboard(data)
    assert native_module()._profile_storyboard(board)["peak_sprites"] == {"value": n, "at_ms": 0}


def test_shorthand_keeps_every_source_point_and_global_order() -> None:
    data = HEADER + b" V,0,0,,854,480\n F,0,0,100,1\n M,4,10,20,1,2,3,4,5,6\n"
    source = parse_storyboard(data)
    assert source.assets == ("sb/black.png",)
    sprite = source.sprites[0]
    assert sprite.ordinal == 0 and sprite.line == 2 and sprite.position == (320, 240)
    assert sprite.window == (0, 100)
    moves = sprite.track("M")
    assert [(s.start, s.end, s.first, s.last, s.easing, s.line, s.index) for s in moves] == [
        (10, 20, (1, 2), (3, 4), 4, 5, 0),
        (20, 30, (3, 4), (5, 6), 4, 5, 1),
    ]
    assert sprite.track("V")[0].first == sprite.track("V")[0].last == (854, 480)
    assert sprite.commands[0].raw == " V,0,0,,854,480"
    assert (
        parse_storyboard(data + HEADER.split(b"\n")[1] + b"\n F,0,0,10,1\n").sprites[1].ordinal == 1
    )


@pytest.mark.parametrize(
    "line",
    [
        b" L,0,4\n",
        b" F,99,0,1,0,1\n",
        b" F,0,2,1,0,1\n",
        b" M,0,0,1,1,2,3\n",
        b" R,0,0,1,nan\n",
        b" R,0,0,1,1_0\n",
        b" F,0,1_0,20,0,1\n",
        b" M,0,2147483646,2147483647,1,2,3,4,5,6\n",
    ],
)
def test_unknown_or_invalid_commands_refuse_without_dropping_them(line: bytes) -> None:
    with pytest.raises(ValueError):
        parse_storyboard(HEADER + line)


@pytest.mark.parametrize(
    "path", ["../outside.png", "/absolute.png", "sb\\other.png", "C:other.png", ".", "sb/\x00.png"]
)
def test_artwork_references_cannot_escape_the_input(path: str) -> None:
    with pytest.raises(ValueError, match="unsafe artwork path"):
        parse_storyboard(HEADER.replace(b"sb/black.png", path.encode()) + b" F,0,0,10,1\n")


def test_original_sized_image_is_preserved_in_native_coordinates() -> None:
    source = parse_storyboard(HEADER + b" V,0,0,,854,480\n F,0,0,275537,1\n")
    node = native_image(source.sprites[0], "sha256:" + "a" * 64, (1, 1))
    assert type(node) is Image
    assert node.asset == "sha256:" + "a" * 64
    assert (node.width, node.height) == (1.125, 1.125)
    assert node.transform.position == (480, 270)
    assert node.transform.scale == (854, 480)
    assert node.during[1].resolve() == 275537


def test_color_and_easing_are_lowered_as_typed_native_curves() -> None:
    sprite = parse_storyboard(HEADER + b" C,12,0,10,255,0,0,0,255,0\n F,0,0,10,1\n").sprites[0]
    node = native_image(sprite, "sha256:" + "a" * 64, (3, 5))
    assert node.tint.segments[0].ease.value == "in_quint_v1"
    assert node.tint.segments[0].from_value.r == 1
    assert node.tint.segments[0].to_value.g == 1
    assert node.order == sprite.ordinal
    with pytest.raises(ValueError, match="pixel dimensions"):
        native_image(sprite, "sha256:" + "a" * 64, (True, 1))


def test_native_timeline_direct_commands_keep_elementary_easing_and_anchors(tmp_path: Path) -> None:
    source = parse_storyboard(
        HEADER + b" M,4,0,100,300,220,400,260\n"
        b" V,12,0,100,1,2,3,4\n"
        b" R,13,0,100,0.1,0.4\n"
        b" F,17,0,100,0,1\n"
        b" C,0,0,50,255,0,11,7,255,8\n"
        b" C,0,60,,0,200,111\n"
    ).sprites[0]
    digest = "a" * 64
    reference = f"sha256:{digest}"
    row = native_image(source, reference, (3, 5))
    scene = Scene("direct", Canvas(960, 540), (row,), compositing_profile=ENCODED_PROFILE).lower(
        asset_resolver=lambda _: ImageAsset(reference, digest, 3, 5)
    )
    admitted = validate_draw_scene(scene.to_dict())
    path, lines, _, _ = _sprite_commands(MotionProof(json.loads(admitted.plan)), admitted.rects[0])
    content = "[Events]\n" + "\n".join(lines) + "\n"
    emitted = parse_storyboard(content.encode()).sprites[0]
    assert emitted.asset == path and emitted.window == source.window
    for code in ("M", "V", "R", "F", "C"):
        for before, after in zip(source.track(code), emitted.track(code), strict=True):
            assert (after.start, after.end, after.easing) == (
                before.start,
                before.end,
                before.easing,
            )
            assert after.first == pytest.approx(before.first)
            assert after.last == pytest.approx(before.last)
    osb = tmp_path / "timeline.osb"
    osb.write_text(content, encoding="utf-8")
    (sprite,) = read_osb(osb)
    assert sprite["layer"] == "Background"
    assert _track(sprite, "M", 25, ()) == pytest.approx((343.75, 237.5))
    assert _track(sprite, "V", 25, ()) == pytest.approx((1.001953125, 2.001953125))
    assert _track(sprite, "R", 25, ()) == pytest.approx((0.32880859375,))
    assert _track(sprite, "F", 25, ()) == pytest.approx((0.1464466094,))
    assert _track(sprite, "C", 25, ()) == pytest.approx((131, 127.5, 9.5))


def test_parser_preserves_overlaps_and_lowering_refuses_unverified_resolution() -> None:
    sprite = parse_storyboard(HEADER + b" F,0,0,20,0,1\n F,0,10,30,1,0\n").sprites[0]
    assert len(sprite.commands) == 2
    with pytest.raises(ValueError, match="overlapping F"):
        native_image(sprite, "sha256:" + "a" * 64, (1, 1))
    assert replace(sprite, ordinal=3).ordinal == 3


def test_instant_color_then_same_start_hold_preserves_the_initial_color() -> None:
    sprite = parse_storyboard(
        HEADER + b" F,0,0,100,1\n C,12,20,,255,100,112,177,110,255\n"
        b" C,0,20,40,177,110,255\n C,13,40,60,177,110,255,255,100,112\n"
    ).sprites[0]
    node = native_image(sprite, "sha256:" + "a" * 64, (1, 1))
    assert len(sprite.track("C")) == 3
    assert len(node.tint.segments) == 2
    assert node.tint.default.r == 1
    assert node.tint.default.b == 112 / 255
    assert node.tint.segments[0].from_value.r == 177 / 255
    assert node.tint.segments[0].from_value.b == 1
    assert node.tint.segments[0].start.resolve() == 20


def test_timeline_storyboard_preserves_color_before_coincident_opening_commands() -> None:
    source = parse_storyboard(
        HEADER + b" F,0,0,100,1\n C,12,0,,255,100,112,177,110,255\n"
        b" C,0,0,40,177,110,255\n C,13,40,60,177,110,255,255,100,112\n"
    ).sprites[0]
    digest = "a" * 64
    reference = f"sha256:{digest}"
    row = native_image(source, reference, (1, 1))
    scene = Scene("opening", Canvas(960, 540), (row,), compositing_profile=ENCODED_PROFILE).lower(
        asset_resolver=lambda _: ImageAsset(reference, digest, 1, 1)
    )
    admitted = validate_draw_scene(scene.to_dict())
    _, lines, _, _ = _sprite_commands(MotionProof(json.loads(admitted.plan)), admitted.rects[0])
    emitted = parse_storyboard(("[Events]\n" + "\n".join(lines) + "\n").encode()).sprites[0]
    assert emitted.track("C")[0].first == (255, 100, 112)
    assert emitted.track("C")[1].first == (177, 110, 255)
    assert emitted.track("C")[0].start == emitted.track("C")[1].start == 0


def test_constant_overlap_requires_normalization() -> None:
    sprite = parse_storyboard(HEADER + b" F,0,0,20,1\n F,0,10,30,1\n").sprites[0]
    with pytest.raises(ValueError, match="overlapping F"):
        native_image(sprite, "sha256:" + "a" * 64, (1, 1))


def test_oversized_record_rejected_before_csv() -> None:
    with pytest.raises(ValueError, match="record exceeds"):
        parse_storyboard(HEADER + b" F,0,0,10," + b"," * (256 * 1024))


def test_segment_budget_checked_before_numeric_conversion(monkeypatch: MonkeyPatch) -> None:
    from beatwright.imports import storyboard as osu_storyboard_source

    monkeypatch.setattr(osu_storyboard_source, "MAX_SEGMENTS", 1)
    with pytest.raises(ValueError, match="expanded segment budget"):
        parse_storyboard(HEADER + b" F,0,0,10,invalid,1,1\n")


def test_timeline_storyboard_refuses_an_anchor_with_excess_target_rounding() -> None:
    source = parse_storyboard(HEADER + b" M,0,0,100,33554433,220,400,260\n F,0,0,100,1\n").sprites[
        0
    ]
    digest = "a" * 64
    reference = f"sha256:{digest}"
    row = native_image(source, reference, (3, 5))
    scene = Scene("precision", Canvas(960, 540), (row,), compositing_profile=ENCODED_PROFILE).lower(
        asset_resolver=lambda _: ImageAsset(reference, digest, 3, 5)
    )
    admitted = validate_draw_scene(scene.to_dict())
    # The declared tolerance sets the anchor bound. The same rounding can
    # pass a loose tolerance and exceed a tighter one.
    fidelity = {
        "pixel_tolerance": 1e-9,
        "opacity_tolerance": 0.002,
        "locked": True,
        "anchors_ms": [],
    }
    with pytest.raises(ValueError, match="rounding"):
        _sprite_commands(MotionProof(json.loads(admitted.plan)), admitted.rects[0], fidelity)
