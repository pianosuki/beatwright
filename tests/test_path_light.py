"""Keep the texture in world space and grade the unquantized frame."""

from concurrent.futures import CancelledError
from dataclasses import dataclass, replace
from fractions import Fraction
from math import inf, nan, pi, tau

import pytest

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import (
    Panorama,
    PathCancellation,
    PathClip,
    PathExposure,
    PathFrame,
    PathLimits,
    capture_paths,
)

type Vec = tuple[float, float, float]


@dataclass(frozen=True)
class Lens:
    eye: Vec = (0, 0, 0)
    right: Vec = (1, 0, 0)
    vertical: Vec = (0, 1, 0)
    forward: Vec = (0, 0, 1)
    near: float = 0.1
    focal: float = 6
    orthographic: bool = False


VIEW = Lens()
SKY = Panorama(4, 4, bytes([10, 50, 100, 200]) * 4)
CANVAS = Canvas(12, 8)
WINDOW = (at_ms(0), at_ms(100))
DEFAULT_LIMITS = PathLimits()


def sky_clip(texture: Panorama | None = SKY, limits: PathLimits = DEFAULT_LIMITS) -> PathClip:
    def draw(t: Fraction, frame: PathFrame) -> None:
        frame.panorama("sky", replace(VIEW, eye=(float(t), 1, 2)))
        frame.glow("star", 6, 4, 2, opacity=0.5)

    return capture_paths(
        draw, canvas=CANVAS, during=WINDOW, fps=20, panorama=texture, limits=limits
    )


def test_shared_texture_stays_at_infinity_and_counts_once() -> None:
    clip = sky_clip()
    assert clip.render(0, width=12) == clip.render(50, width=12)
    assert clip.nbytes == len(SKY.pixels) + sum(clip.inspect(t).nbytes for t in clip.times)
    changed = sky_clip(Panorama(4, 4, bytes(16)))
    assert changed.sha256 != clip.sha256
    assert changed.render(0, width=12) != clip.render(0, width=12)
    assert sky_clip(limits=PathLimits(max_bytes=clip.nbytes)).sha256 == clip.sha256
    with pytest.raises(ValueError, match="byte limit"):
        sky_clip(limits=PathLimits(max_bytes=clip.nbytes - 1))
    with pytest.raises(ValueError, match="Panorama"):
        sky_clip(None)


def test_glow_marks_order_and_panorama_edit_keep_exact_order() -> None:
    clip = sky_clip()

    def late(t: Fraction, frame: PathFrame) -> None:
        frame.glow("star", 6, 4, 2, opacity=0.5)
        frame.panorama("sky", VIEW)

    def rotate(t: Fraction, frame: PathFrame) -> None:
        frame.panorama("sky", VIEW, rotation=pi / 2)

    edited = clip.with_paths(0, rotate)
    after = clip.with_frame(0, late)
    assert clip.inspect(0).ids == edited.inspect(0).ids == ("sky", "star")
    assert after.inspect(0).ids == ("star", "sky")
    assert clip.render(0, width=12)[54] == 178
    assert edited.render(0, width=12)[54] == 228
    assert after.render(0, width=12)[54] == 128
    assert edited.render(50, width=12) == clip.render(50, width=12)
    assert edited.panorama is after.panorama is SKY


def test_longitude_wrap_and_interpolation_cross_the_last_column() -> None:
    def draw(t: Fraction, frame: PathFrame) -> None:
        frame.panorama("sky", VIEW, rotation=3 * pi / 4 + float(t) * tau)

    clip = capture_paths(draw, canvas=CANVAS, during=WINDOW, fps=20, panorama=SKY)
    assert clip.render(0, width=12)[54] == 105
    assert clip.render(0, width=12) == clip.render(50, width=12)
    assert len(clip.render(0, width=317)) == 317 * 211


def test_top_bottom_last_row_and_outside_the_band() -> None:
    def draw(t: Fraction, frame: PathFrame) -> None:
        frame.panorama("sky", VIEW, vertical_scale=1.5)

    clip = capture_paths(
        draw,
        canvas=CANVAS,
        during=WINDOW,
        fps=20,
        panorama=Panorama(2, 2, bytes([80, 80, 200, 200])),
    )
    assert clip.render(0, width=12)[6::12] == bytes([0, 0, 86, 141, 200, 200, 200, 0])


def test_sky_cost_and_cancellation() -> None:
    clip = sky_clip(limits=PathLimits(max_work=192))
    with pytest.raises(ValueError, match=r"work limit exceeded.*sky"):
        clip.render(0, width=12)
    stop = PathCancellation()
    stop.cancel()
    with pytest.raises(CancelledError):
        clip.render(0, width=12, cancel=stop)


def test_reject_invalid_panorama_inputs() -> None:
    for width, height, pixels in [(2, 2, b"123"), (1, 4, b"1234"), (100000, 100000, b"")]:
        with pytest.raises(ValueError):
            Panorama(width, height, pixels)

    def draw(t: Fraction, frame: PathFrame) -> None:
        with pytest.raises(ValueError, match="perspective"):
            frame.panorama("sky", replace(VIEW, orthographic=True))
        with pytest.raises(ValueError, match="north"):
            frame.panorama("sky", VIEW, north=(0, 0, 0))
        with pytest.raises(ValueError, match="rotation"):
            frame.panorama("sky", VIEW, rotation=nan)
        frame.panorama("invalid", replace(VIEW, vertical=VIEW.right))

    clip = sky_clip().with_frame(0, draw)
    with pytest.raises(ValueError, match=r"perpendicular.*invalid"):
        clip.render(0, width=12)


def test_exposure_uses_full_precision_and_the_wipe_inverts_each_side() -> None:
    def dot(t: Fraction, frame: PathFrame) -> None:
        frame.disk("moon", 6, 4, 1, opacity=0.003)

    clip = sky_clip().with_frame(0, dot)
    assert clip.render(0, width=12)[54] == 1
    assert clip.render(0, width=12, exposure=PathExposure(0, 129))[54] == 0
    for a, b in [(24, 227), (227, 24)]:
        raw = clip.render(0, width=12, exposure=PathExposure(a, b))
        old = clip.render(0, width=12, exposure=PathExposure(b, a))
        for block in (1, 2):
            assert clip.render(0, width=12, exposure=PathExposure(a, b, (0, 1), block)) == old
            assert clip.render(0, width=12, exposure=PathExposure(a, b, (10, 1), block)) == raw
            mid = clip.render(0, width=12, exposure=PathExposure(a, b, (3, 1), block))
            assert mid[54] == raw[54] and mid[-1] == old[-1]
            assert len(clip.render(0, width=11, exposure=PathExposure(a, b, (3, 1), block))) == 77


def test_invalid_output_levels_are_rejected() -> None:
    for level in (-1, 256):
        with pytest.raises(ValueError, match="levels"):
            PathExposure(level)
    for radius, feather in ((0, 0), (nan, 1), (1, inf)):
        with pytest.raises(ValueError, match="feather"):
            PathExposure(wipe=(radius, feather))


def test_fixed_panorama_sample_spacing_keeps_following_records_editable() -> None:
    def draw(t: Fraction, frame: PathFrame) -> None:
        for step in (0, 17):
            with pytest.raises(ValueError, match="sample step"):
                frame.panorama("bad", VIEW, sample_step=step)
        frame.panorama("sky", VIEW, sample_step=1)
        frame.disk("point", 2, 1, 1)

    clip = capture_paths(draw, canvas=CANVAS, during=WINDOW, fps=20, panorama=SKY)
    assert clip.inspect(0).ids == ("sky", "point")
    assert clip.render(0, width=12)[14] == 255
    assert clip.with_paths(0, draw) is clip
