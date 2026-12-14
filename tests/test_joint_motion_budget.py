"""Check simplification limits for sprite motion, rotation and scale."""

from __future__ import annotations

import math

from beatwright.targets.osu.timeline import _simplified_tracks, _TimelineTrack


def _excursion(delta: tuple[float, ...]) -> _TimelineTrack:
    base = tuple(1.0 for _ in delta)
    middle = tuple(1.0 + d for d in delta)
    return base, [(0, 50, 0, base, middle), (50, 100, 0, middle, base)]


def test_a_rotation_cannot_hide_a_revolution_between_endpoints() -> None:
    turn = _excursion((math.tau,))
    tracks = _simplified_tracks(
        (("R", turn),),
        {"pixel_tolerance": 1.0, "opacity_tolerance": 0.01, "anchors_ms": []},
        (64, 64),
        0,
    )
    assert tracks[0][1] == turn


def test_motion_and_scale_share_the_same_corner_allowance() -> None:
    # Move and scale each shift the right edge by 0.8 logical px. Dropping
    # both shifts it by 1.6 px at the midpoint, beyond the shared allowance.
    motion = _excursion((0.8 * 8 / 9, 0))
    scale = _excursion((0.8 / 50, 0))
    tracks = _simplified_tracks(
        (("M", motion), ("V", scale)),
        {"pixel_tolerance": 1.0, "opacity_tolerance": 0.01, "anchors_ms": []},
        (100, 40),
        0,
    )
    assert sum(len(track[1]) for _, track in tracks) >= 3


def test_constant_rotation_does_not_consume_the_motion_allowance() -> None:
    tracks = _simplified_tracks(
        (("M", _excursion((0.8 * 8 / 9, 0))), ("R", _excursion((0.0,)))),
        {"pixel_tolerance": 1.0, "opacity_tolerance": 0.01, "anchors_ms": []},
        (100, 40),
        0,
    )
    assert len(tracks[0][1][1]) == 1


def test_separate_track_allowances_remain_an_explicit_choice() -> None:
    """The per_track policy gives each motion track its own error allowance."""
    from beatwright.author import Fidelity
    from beatwright.compiler.timeline import _fidelity_record

    assert "motion_budget" not in _fidelity_record(Fidelity())
    fidelity = _fidelity_record(Fidelity(1.0, motion_budget="per_track"))
    assert fidelity["motion_budget"] == "per_track"
    motion = _excursion((0.8 * 8 / 9, 0))
    scale = _excursion((0.8 / 50, 0))
    tracks = _simplified_tracks((("M", motion), ("V", scale)), fidelity, (100, 40), 0)
    assert [len(track[1]) for _, track in tracks] == [1, 1]


def test_separate_tracks_keep_complete_turns_and_pinned_instants() -> None:
    """Keep a full turn even when its endpoints have the same orientation."""
    from beatwright.author import Fidelity, at_ms
    from beatwright.compiler.timeline import _fidelity_record

    full = _excursion((math.tau,))
    policy = _fidelity_record(Fidelity(1, motion_budget="per_track"))
    assert _simplified_tracks((("R", full),), policy, (32, 64), 0)[0][1] == full
    fixed = _fidelity_record(Fidelity(1, anchors=(at_ms(125),), motion_budget="per_track"))
    move = _excursion((0.01, 0))
    assert _simplified_tracks((("M", move),), fixed, (32, 64), 75)[0][1] == move


def test_quantization_cannot_merge_two_different_tracks() -> None:
    from fractions import Fraction

    import pytest

    from beatwright.author import Fidelity
    from beatwright.targets.osu.timeline import DrawOsuUnsupported, _SpriteClock

    clock = _SpriteClock(1, 200, 0.5)
    assert clock.tick(Fraction(7, 2), "Track step") == 3
    assert clock.tick(Fraction(7, 2), "Track end") == 3
    with pytest.raises(DrawOsuUnsupported, match="collide at 4 ms"):
        clock.tick(Fraction(3), "Track start")
    for value in (-0.01, 0.5001):
        with pytest.raises(ValueError, match="time_tolerance_ms"):
            Fidelity(time_tolerance_ms=value)
