"""Read the exported M/V/R/F commands independently at their original sample times."""

from __future__ import annotations

import math
import struct
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from beatwright.targets.osu.visits import (
    Collector,
    Counts,
    Feature,
    Pose,
    Residual,
    SpriteFormat,
    Tolerance,
    Visit,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

_FORMAT = SpriteFormat(texture=(100, 20))
_REGION = Feature(8, 0, math.pi, 200, 300, 60, 15)


def test_same_sprite_uses_the_center_of_a_widescreen_canvas() -> None:
    visit = Visit.from_poses((Pose(20, 640, 360, 150, 30), Pose(140, 640, 360, 150, 30)))
    result = visit.fit(_FORMAT)
    assert result.commands == (
        b" M,0,20,140,320,240,320,240\r\n V,0,20,140,1,1,1,1\r\n F,0,20,140,1,1\r\n"
    )
    assert result.counts == Counts(1, 1, 0, 1)
    assert result.require(Residual(0, 0, 0, 0, 0, 0)) is result
    assert visit.fit(replace(_FORMAT, shorten=True)).commands.endswith(b" F,0,20,140,1\r\n")


def test_search_tolerance_is_separate_from_the_serialized_error() -> None:
    visit = Visit.from_poses(Pose(t, 640.0625, 360, 150, 30, 0.00001, 0.753) for t in (0, 10))
    result = visit.fit(_FORMAT, tolerance=Tolerance(pixels=1e-4, opacity=1e-4))
    assert result.error.x == 0.0625
    assert result.error.radians == pytest.approx(0.00001)
    assert result.error.opacity == pytest.approx(0.003, abs=1e-6)
    with pytest.raises(ValueError, match="x deviation"):
        result.require(Residual(1e-4, 1, 1, 1, 1, 1))
    with pytest.raises(ValueError, match="nonnegative"):
        result.require(Residual(1, 1, 1, 1, 1, math.nan))


@pytest.mark.parametrize(
    "output",
    [
        SpriteFormat(texture=(32, 32), padding=(0.01, 1), compact=True),
        SpriteFormat(texture=(32, 32), canvas=(4096, 65536), compact=True),
    ],
)
def test_compact_scales_fall_back_to_four_places(output: SpriteFormat) -> None:
    visit = Visit.from_poses(Pose(t, 640, 360, 1, 1) for t in (0, 16))
    fit = visit.fit(output, tolerance=Tolerance(pixels=2))
    scale = next(row for row in fit.commands.splitlines() if row.startswith(b" V,"))
    assert scale.split(b",")[4] == b"0.0002"


def test_rounded_movable_keys_respect_the_search_corridor() -> None:
    # At this magnitude the float32 key grid is one pixel. The output
    # position format can represent every integer source coordinate exactly.
    visit = Visit.from_poses(
        Pose(t * 10, 8_500_000 + dx, 0, 1, 1) for t, dx in enumerate((-2, -2, -1, -2))
    )
    output = SpriteFormat(texture=(10, 10), canvas=(64, 48))
    fit = visit.fit(output, tolerance=Tolerance(pixels=0.4, movable=True))
    assert fit.error.x <= 0.4


def _sample(rows: Iterable[str], t: int) -> list[float]:
    values = {"R": [0.0]}
    for row in rows:
        code, curve, start, stop, *raw = row.split(",")
        assert curve == "0"
        a, b = int(start), int(stop)
        if t < a:
            continue
        n = 2 if code in ("M", "V") else 1
        assert len(raw) in (n, n * 2)
        u = min((t - a) / (b - a), 1)
        values[code] = [
            (1 - u) * float(x) + u * float(y) for x, y in zip(raw[:n], raw[-n:], strict=True)
        ]
    return [v for code in "MVRF" for v in values[code]]


@pytest.mark.parametrize("compact", [True, False])
def test_residual_covers_all_samples_including_held_values(compact: bool) -> None:
    source = Visit.from_poses(
        Pose(
            t,
            550 + 90 * math.sin(t / 150),
            260 + 0.4 * t,
            50 + t / 50,
            1 + t % 7 / 10,
            0.4 * math.cos(t / 300),
            min(t / 700, 1),
        )
        for t in range(0, 1024, 11)
    )
    fmt = SpriteFormat(
        texture=(32, 64),
        canvas=(960, 480),
        padding=(2, 4),
        compact=compact,
        trim=True,
        shorten=True,
    )
    result = source.fit(
        fmt,
        tolerance=Tolerance(
            pixels=2.3, smooth=True, movable=True, windows=((140, 330, 0.18),), coverage=(0.25, 34)
        ),
    )
    rows = result.commands.decode().strip().splitlines()
    rows = [r.strip() for r in rows]
    assert sum(result.counts) == len(rows)
    maxima = [0.0] * 6
    for t, *pose in struct.iter_unpack("<i7f", source.data):
        x, y, w, h, angle, alpha = _sample(rows, t)
        motion = [x + 160, y, w * 16, h * 16, angle, alpha]
        for i, val in enumerate(motion):
            maxima[i] = max(maxima[i], abs(val - pose[i]))
    assert tuple(result.error) == pytest.approx(maxima, abs=1e-10)


def test_tighter_windows_are_half_open_and_preserve_musical_attacks() -> None:
    visit = Visit.from_poses([Pose(t, 640 + int(t == 101), 360, 20, 20) for t in (22, 101, 385)])
    loose = Tolerance(pixels=2)
    assert visit.fit(_FORMAT, tolerance=loose).counts.move == 1
    before = replace(loose, windows=((1, 101, 0.15),))
    assert visit.fit(_FORMAT, tolerance=before).counts.move == 1
    hit = replace(loose, windows=((101, 102, 0.15),))
    assert visit.fit(_FORMAT, tolerance=hit).counts.move == 2
    with pytest.raises(ValueError, match="disjoint"):
        visit.fit(_FORMAT, tolerance=replace(loose, windows=((0, 110, 1.0), (101, 200, 0.1))))


def test_a_round_disc_sheds_rotation_only_when_requested() -> None:
    visit = Visit.from_poses([Pose(t, 1, 2, 20, 20, float(t == 20)) for t in (0, 20, 40)])
    assert visit.fit(_FORMAT).counts.rotate == 2
    disc = visit.fit(_FORMAT, tolerance=Tolerance(ellipse=True))
    assert disc.counts.rotate == 0
    assert disc.error.radians == 1


def test_small_angles_are_retained_when_they_move_the_tips() -> None:
    visit = Visit.from_poses(Pose(t, 640, 360, 1_000_000, 20, 0.00009) for t in (0, 16))
    fit = visit.fit(_FORMAT, tolerance=Tolerance(pixels=0.5))
    assert fit.counts.rotate == 1
    assert fit.error.radians < 0.000011


def test_collect_in_birth_order_across_short_gaps_and_angle_wraps() -> None:
    c = Collector(gap_ms=20)
    first = _REGION._replace(angle=1.55)
    assert not c.frame(0, [first, _REGION._replace(key=3)])
    assert not c.frame(20, [first._replace(angle=-1.55)])
    (early,) = c.frame(21, [])
    assert (early.order, early.key, early.visit.summary.end_ms) == (2, 3, 0)
    (late,) = c.finish()
    assert (late.order, late.key, late.visit.summary.end_ms) == (1, 8, 20)
    assert struct.unpack_from("<i7f", late.visit.data, 32)[5] == pytest.approx(math.pi - 1.55)
    assert c.peak_samples == 3
    with pytest.raises(ValueError, match="closed"):
        c.finish()


@pytest.mark.parametrize("limit", ["jump", "turn"])
def test_unchanged_fractional_feature_survives_a_zero_continuity_limit(limit: str) -> None:
    feature = _REGION._replace(x=400.1, y=300.2, width=100, angle=0.1)
    c = Collector(jump=0.0 if limit == "jump" else 450, turn=0.0 if limit == "turn" else 1.45)
    assert not c.frame(0, [feature])
    assert not c.frame(1, [feature])
    (completed,) = c.finish()
    assert (completed.visit.summary.start_ms, completed.visit.summary.end_ms) == (0, 1)


def test_a_wrapped_angle_can_start_a_new_visit_at_the_representation_limit() -> None:
    feature = _REGION._replace(period=math.tau, angle=999_999.9)
    wrapped = feature._replace(angle=1_000_000.1 - math.tau)
    c = Collector()
    c.frame(0, [feature])
    (first,) = c.frame(1, [wrapped])
    (second,) = c.finish()
    assert first.visit.summary.end_ms == 0
    assert second.visit.summary.start_ms == 1
    assert struct.unpack("<i7f", second.visit.data)[5] == pytest.approx(
        wrapped.angle, abs=0.04, rel=0
    )


@pytest.mark.parametrize(
    "next_feature",
    [
        _REGION._replace(period=math.tau),
        _REGION._replace(texture=1),
        _REGION._replace(x=800),
        _REGION._replace(angle=1.5),
    ],
)
def test_discontinuities_never_interpolate_between_visits(next_feature: Feature) -> None:
    c = Collector()
    c.frame(10, [_REGION])
    (previous,) = c.frame(20, [next_feature])
    assert previous.visit.summary.end_ms == 10
    (after,) = c.finish()
    assert after.visit.summary.start_ms == 20
    assert after.order > previous.order
    with pytest.raises(ValueError, match="at least two"):
        previous.visit.fit(_FORMAT)


def test_collection_is_bounded_and_a_corrupt_frame_retires_the_stream() -> None:
    c = Collector(max_live_samples=1)
    c.frame(10, [_REGION])
    with pytest.raises(ValueError, match="budget"):
        c.frame(12, [_REGION])
    with pytest.raises(ValueError, match="closed"):
        c.finish()
    with pytest.raises(ValueError, match="Duplicate"):
        Collector().frame(0, [_REGION, _REGION])
    with pytest.raises(ValueError, match="complete feature"):
        Collector().packed(1, b"x")
    with pytest.raises(ValueError, match="opacity"):
        Collector().packed(0, struct.pack("<II8d", *_REGION._replace(opacity=math.nan)))
    with pytest.raises(ValueError, match="increasing"):
        c = Collector()
        c.frame(5, [])
        c.frame(5, [])


def test_rejects_malformed_visits_and_invalid_output_dimensions() -> None:
    with pytest.raises(ValueError, match="complete sprite"):
        Visit(b"")
    with pytest.raises(ValueError, match="timestamps"):
        Visit.from_poses([Pose(0, 0, 0, 1, 1)] * 2)
    with pytest.raises(ValueError, match="timestamps"):
        Visit(struct.pack("<i7f", 0, 0, 0, 1, 1, math.nan, 1, 0))
    with pytest.raises(ValueError, match="integer dimensions"):
        SpriteFormat(texture=(True, 2))
    with pytest.raises(ValueError, match="32768"):
        Visit.from_poses(Pose(t, 0, 0, 1, 1) for t in range(32769))
    visit = Visit.from_poses([Pose(0, 1, 1, 1, 1), Pose(1, 1, 1, 1, 1)])
    with pytest.raises(ValueError, match="padding"):
        visit.fit(replace(_FORMAT, padding=(math.inf, 1)))
    with pytest.raises(ValueError, match="tolerance"):
        visit.fit(_FORMAT, tolerance=Tolerance(pixels=0))


def test_unguarded_search_exposes_the_old_residual() -> None:
    visit = Visit.from_poses(
        Pose(t * 10, 8_500_000 + dx, 0, 1, 1) for t, dx in enumerate((-2, -2, -1, -2))
    )
    output = SpriteFormat(texture=(10, 10), canvas=(64, 48))
    fit = visit.fit(output, tolerance=Tolerance(pixels=0.4, movable=True, guard_rounding=False))
    assert fit.error.x == pytest.approx(0.5)
