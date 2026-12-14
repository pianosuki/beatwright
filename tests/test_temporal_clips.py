from __future__ import annotations

from collections.abc import Callable
from fractions import Fraction

import pytest

from beatwright.model.temporal import (
    ClipClock,
    ClockSample,
    Duration,
    MeterEvent,
    PlacedClock,
    Side,
    TempoEvent,
    TempoMap,
    TimeDomainError,
    Unit,
    at_ms,
    ms,
    pulses,
    quarters,
)


def test_musical_clip_follows_tempo_inside_clip_elapsed_clip_stays_fixed() -> None:
    tempo = TempoMap(
        tempos=(TempoEvent(0, 500), TempoEvent(1000, 250)),
        meters=(MeterEvent(0, 4, 4),),
        extrapolate_before=True,
        extrapolate_after=True,
    )
    pulse = ClipClock(quarters(1))
    placed = pulse.place(at=at_ms(750), tempo=tempo)
    assert placed.start_ms == 750
    assert placed.end_ms == 1125
    assert placed.sample(1000).position == quarters("1/2")
    assert placed.sample(1125).position == quarters(1)
    assert placed.visible(1125) is False
    fixed = ClipClock(ms(120)).place(at=at_ms(750), tempo=tempo)
    assert fixed.end_ms == 870
    # Keep placement indexing stable with exact musical offsets and no copied ms durations.
    train = [pulse.place(at=at_ms(750) + quarters(i), tempo=tempo) for i in range(32)]
    assert train[0].end_ms == train[1].start_ms
    assert train[0].visible(train[1].start_ms) is False
    assert train[1].visible(train[1].start_ms) is True
    assert train[0].end_ms - train[0].start_ms == 375
    assert train[1].end_ms - train[1].start_ms == 250
    assert train[-1].start_ms == 8625


def test_reversed_clock_samples_terminal_endpoint_then_source_left_limits() -> None:
    original = ClipClock(ms(100))
    reverse = original.reverse()
    assert original.sample(ms(0)).position == ms(0)
    assert reverse.sample(ms(0)).position == ms(100)
    assert reverse.sample(ms(0)).terminal is True
    assert reverse.sample(ms(0)).side is Side.RIGHT
    assert reverse.sample(ms(50)).position == ms(50)
    assert reverse.sample(ms(50)).side is Side.LEFT
    assert reverse.sample(ms(50), side=Side.LEFT).side is Side.RIGHT
    assert reverse.sample(ms(100)).position == ms(0)
    assert reverse.sample(ms(100)).side is Side.RIGHT
    assert reverse.visible(ms(100)) is False
    assert reverse.reverse() == original
    assert reverse.place(at=at_ms(200)).sample(250) == reverse.sample(ms(50))


def test_trim_and_retime_compose_clock_maps_preserving_source_coordinates() -> None:
    original = ClipClock(quarters(1))
    cropped = original.trim(start=quarters("1/4"), end=quarters("3/4"))
    assert cropped.duration == quarters("1/2")
    assert cropped.sample(quarters(0)).position == quarters("1/4")
    assert cropped.sample(quarters("1/2")).position == quarters("3/4")
    slow_reverse = cropped.reverse().retime(speed="1/2")
    assert slow_reverse.duration == quarters(1)
    assert slow_reverse.sample(quarters(0)).position == quarters("3/4")
    assert slow_reverse.sample(quarters(0)).side is Side.RIGHT
    assert slow_reverse.sample(quarters(0)).terminal is False
    assert slow_reverse.sample(quarters("1/2")).position == quarters("1/2")
    assert slow_reverse.sample(quarters(1)).position == quarters("1/4")
    assert slow_reverse.retime(speed=2).reverse() == cropped
    assert original.source_start == 0
    assert original.source_rate == 1
    assert original.duration == quarters(1)


def test_transformed_visibility_and_terminal_evaluation_remain_separate() -> None:
    view = ClipClock(ms(100)).reverse().trim(start=ms(20), end=ms(80)).retime(speed=3)
    assert view.duration == ms(20)
    assert view.sample(ms(0)).position == ms(80)
    assert view.sample(ms(20)).position == ms(20)
    assert view.visible(ms(0))
    assert not view.visible(ms(-1))
    assert not view.visible(ms(20))
    assert not view.visible(ms(100))
    placed = view.place(at=at_ms("-1/3"))
    assert placed.sample(Fraction(59, 3)).position == ms(20)
    assert not placed.visible(Fraction(59, 3))
    assert placed.sample(Fraction(29, 3)).position == ms(50)


def test_clip_time_rejects_unsupported_units_bad_domains_and_untyped_positions() -> None:
    for duration in (ms(0), ms(-1), quarters(-1), pulses(1)):
        with pytest.raises((ValueError, TypeError)):
            ClipClock(duration)
    with pytest.raises(TypeError):
        ClipClock(100)
    for kwargs in (
        {"source_start": -1},
        {"source_start": 1},
        {"source_rate": 0},
        {"source_rate": -1},
        {"source_extent": 0},
        {"source_extent": 99},
    ):
        with pytest.raises(ValueError):
            ClipClock(ms(100), **kwargs)
    clip = ClipClock(ms(100))
    for bad in (quarters(1), pulses(1), 1):
        with pytest.raises(TypeError):
            clip.sample(bad)
        with pytest.raises(TypeError):
            clip.visible(bad)
        with pytest.raises(TypeError):
            clip.trim(start=ms(0), end=bad)
    with pytest.raises(TypeError):
        clip.sample(ms(0), side="right")
    for position in (ms(-1), ms(101)):
        with pytest.raises(TimeDomainError):
            clip.sample(position)
    for start, end in ((0, 0), (-1, 1), (10, 9), (1, 101)):
        with pytest.raises(ValueError):
            clip.trim(start=ms(start), end=ms(end))
    for speed in (0, -1, "-1/2"):
        with pytest.raises(ValueError):
            clip.retime(speed=speed)
    for speed in (True, 0.5):
        with pytest.raises(TypeError):
            clip.retime(speed=speed)


def test_placement_requires_clock_for_musical_units_and_exact_global_samples() -> None:
    with pytest.raises(TimeDomainError, match="tempo map"):
        ClipClock(quarters(1)).place(at=at_ms(0))
    with pytest.raises(TypeError):
        ClipClock(ms(100)).place(at=0)
    with pytest.raises(TypeError):
        PlacedClock("bad", at_ms(0))
    with pytest.raises(TypeError):
        ClipClock(ms(100)).place(at=at_ms(0), tempo="bad")
    placed = ClipClock(ms(100)).place(at=at_ms(20))
    for time in (19, 121):
        with pytest.raises(TimeDomainError):
            placed.sample(time)
    with pytest.raises(TypeError):
        placed.sample(20.0)
    with pytest.raises(TypeError):
        placed.visible(True)


def test_many_exact_clock_compositions_preserve_identity_without_rounding() -> None:
    original = ClipClock(Duration("30000/1001", Unit.MILLISECONDS))
    transformed = original
    for _ in range(40):
        transformed = transformed.reverse().retime(speed="7/3").reverse().retime(speed="3/7")
    assert transformed == original
    for i in range(101):
        position = original.duration * Fraction(i, 100)
        assert transformed.sample(position) == original.sample(position)


def test_trimmed_terminal_point_is_preserved_by_reversal_at_a_source_jump() -> None:
    cropped = ClipClock(ms(100)).trim(start=ms(20), end=ms(50))
    terminal = cropped.sample(ms(30))
    reversed_entry = cropped.reverse().sample(ms(0))
    assert terminal == reversed_entry
    assert terminal.position == ms(50)
    assert terminal.side is Side.RIGHT

    # Source value jumps 1 -> 9 exactly at the trim endpoint.
    def source_step(sample: ClockSample) -> int:
        position = sample.position.value
        return 9 if position > 50 or (position == 50 and sample.side is Side.RIGHT) else 1

    assert source_step(terminal) == source_step(reversed_entry) == 9
    assert source_step(cropped.reverse().sample(ms("1/10"))) == 1
    reversed_crop = ClipClock(ms(100)).reverse().trim(start=ms(20), end=ms(50))
    assert reversed_crop.sample(ms(30)) == reversed_crop.reverse().sample(ms(0))
    assert reversed_crop.reverse().reverse() == reversed_crop
    assert cropped.reverse().reverse() == cropped


def test_endpoint_selections_are_validated() -> None:
    for name in ("start_side", "end_side"):
        with pytest.raises(TypeError, match="Side"):
            ClipClock(ms(100), **{name: "right"})


def test_defined_endpoint_values_are_distinct_from_directional_limits() -> None:
    reverse = ClipClock(ms(100)).reverse()
    assert reverse.sample(ms(0)).side is Side.RIGHT
    assert reverse.sample(ms(0), side=Side.RIGHT).side is Side.LEFT
    assert reverse.sample(ms(0), side=Side.LEFT).side is Side.RIGHT
    assert reverse.sample(ms(100)).side is Side.RIGHT
    assert reverse.sample(ms(100), side=Side.RIGHT).side is Side.LEFT
    trimmed = reverse.trim(start=ms(0), end=ms(50)).reverse()
    assert trimmed.sample(ms(50)) == reverse.sample(ms(0))
    assert trimmed.sample(ms(50), side=Side.RIGHT).side is Side.RIGHT
    assert trimmed.sample(ms(50), side=Side.LEFT).side is Side.LEFT
    assert reverse.reverse() == ClipClock(ms(100))


def test_clock_samples_cannot_hold_mutable_or_untyped_fields() -> None:
    for position in ([], pulses(1), 0):
        with pytest.raises(TypeError, match="position"):
            ClockSample(position, Side.RIGHT, False)
    for side, terminal in (("right", False), (Side.RIGHT, []), (Side.LEFT, 1)):
        with pytest.raises(TypeError, match="Side and a boolean"):
            ClockSample(ms(1), side, terminal)


def test_flattened_clock_maps_match_independent_recursive_views() -> None:
    from random import Random

    type Reference = Callable[[Fraction, Side | None], tuple[Fraction, Side]]

    rng = Random(512089)
    original_duration = Fraction(100)
    for _ in range(25):
        clip = ClipClock(ms(original_duration))
        duration = original_duration

        def reference(position: Fraction, side: Side | None) -> tuple[Fraction, Side]:
            return position, side if side is not None else Side.RIGHT

        for _ in range(12):
            previous, old_duration = reference, duration
            operation = rng.randrange(3)
            if operation == 0:
                clip = clip.reverse()

                def reference(
                    position: Fraction,
                    side: Side | None,
                    previous: Reference = previous,
                    old_duration: Fraction = old_duration,
                ) -> tuple[Fraction, Side]:
                    if side is None and position in (0, old_duration):
                        return previous(old_duration - position, None)
                    direction = side if side is not None else Side.RIGHT
                    return previous(
                        old_duration - position,
                        Side.LEFT if direction is Side.RIGHT else Side.RIGHT,
                    )

            elif operation == 1:
                speed = Fraction(rng.randrange(1, 8), rng.randrange(1, 8))
                clip = clip.retime(speed=speed)
                duration /= speed

                def reference(
                    position: Fraction,
                    side: Side | None,
                    previous: Reference = previous,
                    speed: Fraction = speed,
                ) -> tuple[Fraction, Side]:
                    return previous(position * speed, side)

            else:
                start = duration * Fraction(rng.randrange(0, 5), 10)
                end = duration * Fraction(rng.randrange(6, 11), 10)
                clip = clip.trim(start=ms(start), end=ms(end))
                duration = end - start

                def reference(
                    position: Fraction,
                    side: Side | None,
                    previous: Reference = previous,
                    start: Fraction = start,
                ) -> tuple[Fraction, Side]:
                    return previous(start + position, side)

            for position in (Fraction(0), duration / 3, duration * 2 / 3, duration):
                for side in (None, Side.LEFT, Side.RIGHT):
                    actual = clip.sample(ms(position), side=side)
                    expected_position, expected_side = reference(position, side)
                    assert actual.position == ms(expected_position)
                    assert actual.side is expected_side
                    assert actual.terminal is (expected_position == original_duration)
