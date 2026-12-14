"""Occlusion, fades and color on the unquantized path canvas."""

from __future__ import annotations

from concurrent.futures import CancelledError
from fractions import Fraction
from math import inf, nan
from typing import TYPE_CHECKING

import pytest

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import (
    PathCancellation,
    PathClip,
    PathExposure,
    PathFrame,
    PathLimits,
    PathTint,
    capture_paths,
)

if TYPE_CHECKING:
    from beatwright.author.paths import DrawPaths


DEFAULT_LIMITS = PathLimits()


def build(draw: DrawPaths, limits: PathLimits = DEFAULT_LIMITS) -> PathClip:
    return capture_paths(
        draw, canvas=Canvas(16, 12), during=(at_ms(0), at_ms(50)), fps=40, limits=limits
    )


def wall(t: Fraction, frame: PathFrame) -> None:
    frame.face("wall", ((2, 2), (10, 2), (10, 6), (2, 6)))


def pin(t: Fraction, frame: PathFrame) -> None:
    frame.face("pin", ((8, 6), (9, 6), (9, 7), (8, 7)), level=1)


def test_overwrite_and_restore_a_polygon_in_place() -> None:
    def draw(t: Fraction, frame: PathFrame) -> None:
        frame.face("field", ((0, 0), (16, 0), (16, 12), (0, 12)), level=0.4)
        wall(t, frame)
        frame.face("lintel", ((2, 2), (10, 2), (10, 3), (2, 3)), level=0.8)
        frame.stroke("stroke", ((0, 4, 1), (16, 4, 1)))
        frame.disk("spot", 7, 5, 1)

    clip = build(draw)
    sample = clip.inspect(0)
    assert sample.ids == ("field", "wall", "lintel", "stroke", "spot")
    assert sample.vertices == 15
    gray = clip.render(0, width=16)
    assert gray[2 * 16 + 2 : 2 * 16 + 11] == bytes([204] * 8 + [102])
    assert gray[3 * 16 + 1 : 3 * 16 + 11] == bytes([102] + [0] * 8 + [102])
    assert gray[4 * 16 + 2 : 4 * 16 + 10] == bytes([255] * 8)
    assert gray[5 * 16 + 7] == 255 and gray[6 * 16 + 7] == 128
    assert gray[6 * 16 + 4] == 102
    changed = clip.with_paths(0, lambda t, f: f.face("wall", ((3, 3), (6, 2), (6, 5)), level=0.3))
    assert changed.inspect(0).ids == sample.ids
    assert changed.inspect(0).vertices == 14
    assert changed.render(0, width=16) != gray == changed.render(25, width=16)
    assert changed.with_paths(0, wall).sha256 == clip.sha256


def test_triangle_seams_and_half_open_scaling() -> None:
    def draw(t: Fraction, f: PathFrame) -> None:
        # The square spans the footprints of samples 0 through 11.
        f.face("a", ((-0.5, -0.5), (11.5, -0.5), (-0.5, 11.5)), level=1)
        f.face("b", ((-0.5, 11.5), (11.5, 11.5), (11.5, -0.5)), level=1)

    for w in (8, 16, 32, 48):
        row = bytes([255] * (3 * w // 4) + [0] * (w // 4))
        assert build(draw).render(0, width=w) == row * (3 * w // 4)


def test_integer_vertices_follow_pixel_centers_when_enlarged() -> None:
    def draw(t: Fraction, f: PathFrame) -> None:
        f.face("a", ((0, 0), (12, 0), (0, 12)), level=1)
        f.face("b", ((0, 12), (12, 12), (12, 0)), level=1)

    pixels = build(draw).render(0, width=32)
    row = bytes([0] + [255] * 24 + [0] * 7)
    assert pixels == bytes(32) + row * 23


def test_degenerate_and_self_intersecting_faces() -> None:
    def draw(t: Fraction, f: PathFrame) -> None:
        f.face("bow", ((4, 1), (12, 9), (4, 9), (12, 1)), level=1)
        f.face("fold", ((4, 3), (12, 3), (4, 3)))

    gray = build(draw).render(0, width=16)
    assert gray[3 * 16 : 4 * 16] == gray[7 * 16 : 8 * 16] == bytes([0] * 6 + [255] * 4 + [0] * 6)
    assert not any(gray[5 * 16 : 6 * 16])


def test_invalid_polygons_respect_vertex_and_work_budgets() -> None:
    with pytest.raises(ValueError, match="three vertices"):
        build(lambda t, f: f.face("small", [(1, 1), (2, 2)]))
    with pytest.raises(ValueError, match="coordinates"):
        build(lambda t, f: f.face("x", [(1, nan)] * 4))
    with pytest.raises(ValueError, match="opacity"):
        build(lambda t, f: f.face("x", [(1, 1)] * 3, level=2))
    with pytest.raises(ValueError, match="vertex limit"):
        build(wall, PathLimits(max_vertices=3))
    with pytest.raises(ValueError, match=r"work limit.*wall"):
        build(wall, PathLimits(max_work=214)).render(0, width=16)


def test_yuv_matches_luma_and_uses_planar_subsampled_color() -> None:
    clip = build(pin)
    neutral = clip.render(0, width=16, format="yuv420p")
    assert neutral == clip.render(0, width=16) + bytes([128] * 96)
    for block in (1, 2):
        exp = PathExposure(227, 24, (1, 3), block, tint=PathTint((91, 98, 220), gain=1.8))
        yuv = clip.render(0, width=16, format="yuv420p", exposure=exp)
        assert len(yuv) == 288 and yuv[:192] == clip.render(0, width=16, exposure=exp)
        assert yuv[6 * 16 + 8] == 91
        assert yuv[192 + 28] == 121 and yuv[240 + 28] == 151
        assert yuv[192:].count(128) == 94
    with pytest.raises(ValueError, match="even output dimensions"):
        clip.render(0, width=15, format="yuv420p")
    with pytest.raises(ValueError, match="even output dimensions"):
        clip.render(0, width=12, format="yuv420p")


def test_tint_uses_coverage_before_inversion_and_falloff_is_in_canvas_units() -> None:
    def field(t: Fraction, f: PathFrame) -> None:
        f.face("light", ((0, 0), (16, 0), (16, 12), (0, 12)), level=0.5)

    exp = PathExposure(227, 24, block=2, tint=PathTint((91, 98, 220), gain=2, ring=(5, 0.01, 0)))
    # With a 2 by 2 block on this even canvas the first center is (1,1).
    # At (11,1) the radius is sqrt(34) and the whole block stays neutral.
    gray = build(field).render(0, width=16, exposure=exp)
    assert gray == bytes([126] * 192)
    exp = PathExposure(
        227, 24, block=2, tint=PathTint((91, 98, 220), gain=2, ring=(2**0.5, 0.01, 0))
    )
    gray = build(field).render(0, width=16, exposure=exp)
    assert gray.count(91) == 16
    assert gray[4 * 16 + 6 : 4 * 16 + 10] == bytes([91] * 4)


def test_fade_and_symmetric_light_without_feedback() -> None:
    clip = build(pin)
    for value in (0, 16, 235, 255):
        exp = PathExposure(227, 24, fade=(value, 1))
        assert clip.render(0, width=16, exposure=exp) == bytes([value] * 192)
    exp = PathExposure(24, 227, fade=(16, 0.5))
    gray = clip.render(0, width=16, exposure=exp)
    assert gray[0] == 20 and gray[104] == 122
    exp = PathExposure(cross_glow=(0.47, 1, 3))
    gray = clip.render(0, width=16, exposure=exp)
    assert gray[104] == 255
    assert gray[101] == gray[107] > 0 and gray[103] == gray[105] > gray[101]
    assert gray[88] == gray[120] > 0
    assert gray[102] == gray[72] == 0
    with pytest.raises(ValueError, match="work limit"):
        build(pin, PathLimits(max_work=512)).render(0, width=16, exposure=exp)
    cancel = PathCancellation()
    cancel.cancel()
    with pytest.raises(CancelledError):
        clip.render(0, width=16, exposure=exp, cancel=cancel, format="yuv420p")


@pytest.mark.parametrize("value", [nan, inf, -1.0, 300.0])
def test_invalid_effects(value: float) -> None:
    with pytest.raises(ValueError, match="YUV"):
        PathTint((value, 100, 0))
    with pytest.raises(ValueError, match="gain"):
        PathTint((91, 98, 220), gain=value)
    with pytest.raises(ValueError, match="ring"):
        PathTint((91, 98, 220), ring=(1, 2, value))
    with pytest.raises(ValueError, match="Fade"):
        PathExposure(fade=(0, value))
    with pytest.raises(ValueError, match="Cross glow"):
        PathExposure(cross_glow=(0.1, value, 7))


def test_rgb_still_uses_limited_range_and_the_encoded_chroma_sample() -> None:
    clip = build(pin)
    levels = PathExposure(16, 235, tint=PathTint((91, 98, 220)))
    rgb = clip.render(0, width=16, format="rgb24", exposure=levels)
    assert len(rgb) == 16 * 12 * 3
    start = (6 * 16 + 8) * 3
    # The lone bright pixel shares U=121 and V=151 with three dark pixels.
    assert rgb[start : start + 6] == bytes((124, 71, 73, 36, 0, 0))
    assert rgb[:start] == bytes(start)
    with pytest.raises(ValueError, match="even output dimensions"):
        clip.render(0, width=15, format="rgb24")


def test_bright_gain_preserves_subpixel_coverage_and_clips_only_at_output() -> None:
    def light(t: Fraction, frame: PathFrame) -> None:
        frame.stroke("dim", ((3, 3, 0.5), (13, 3, 0.5)), response="bright")
        frame.stroke("lit", ((3, 5, 0.5), (13, 5, 0.5)), response="bright", gain=1.5)
        frame.stroke("full", ((3, 7, 2), (13, 7, 2)), response="bright", gain=1.5)

    clip = build(light)
    gray = clip.render(0, width=16, exposure=PathExposure(24, 227))
    assert [gray[y * 16 + 7] for y in (3, 5, 7)] == [148, 193, 227]
    inverse = clip.render(0, width=16, exposure=PathExposure(227, 24, (-1, 2)))
    assert inverse[7 * 16 + 7] == 227
    for invalid in (-1.0, nan, inf, 1.6001, True):
        with pytest.raises(ValueError, match="gain"):
            build(
                lambda t, f, invalid=invalid: f.stroke(
                    "bad", [(0, 1, 1), (1, 1, 1)], response="bright", gain=invalid
                )
            )
    with pytest.raises(ValueError, match="bright"):
        build(lambda t, f: f.stroke("bad", [(0, 1, 1), (1, 1, 1)], gain=1.1))
    with pytest.raises(ValueError, match="opacity"):
        build(lambda t, f: f.stroke("bad", [(0, 1, 1), (1, 1, 1)], response="bright", opacity=1.1))


def test_illuminated_tips_and_small_disks_preserve_coverage() -> None:
    def draw(t: Fraction, f: PathFrame) -> None:
        f.disk("tip", 4, 4, 0.2, gain=1.25)
        f.stroke("start", ((8, 4, 1), (8, 4, 1)), response="bright")
        f.stroke("still", ((12, 4, 1), (12, 4, 1)))

    pixels = build(draw).render(0, width=16)
    assert list(pixels[68:77:4]) == [128, 255, 0]
    assert sum(pixels) == 383
    with pytest.raises(ValueError, match="gain"):
        build(lambda t, f: f.disk("invalid", 4, 4, 1, gain=1.60001))
    with pytest.raises(ValueError, match="opacity"):
        build(lambda t, f: f.disk("invalid", 4, 4, 1, opacity=1.01))
