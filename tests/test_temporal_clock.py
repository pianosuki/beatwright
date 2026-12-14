"""Check V2 time behavior with an independent integral that skips prepared axes."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import FrozenInstanceError
from fractions import Fraction
from itertools import pairwise
from random import Random

import pytest

from beatwright.model.temporal import (
    Duration,
    Instant,
    MeterEvent,
    TempoEvent,
    TempoMap,
    TimeDomainError,
    Unit,
    at_ms,
    ms,
    pulses,
    quarters,
)


def clock(*, before: bool = True, after: bool = True) -> TempoMap:
    return TempoMap(
        tempos=(TempoEvent(0, 500), TempoEvent(1000, 250)),
        meters=(MeterEvent(0, 6, 8), MeterEvent(1500, 4, 4)),
        extrapolate_before=before,
        extrapolate_after=after,
    )


def test_ordered_offsets_cross_tempo_boundary_without_reordering() -> None:
    musical_first = at_ms(750) + quarters(1) + ms(100)
    elapsed_first = at_ms(750) + ms(100) + quarters(1)
    assert musical_first.resolve(clock()) == 1225
    assert elapsed_first.resolve(clock()) == 1175
    assert musical_first.offsets == (quarters(1), ms(100))
    assert musical_first != elapsed_first
    assert musical_first.anchor_ms == 750
    assert (musical_first - ms(100) - quarters(1)).resolve(clock()) == 750


def test_three_units_are_distinct_and_meter_does_not_reset_quarters() -> None:
    c = clock()
    assert c.offset(750, quarters(2)) == 1375
    assert c.offset(750, pulses(2)) == 1125
    assert c.offset(750, ms(2)) == 752
    # The 6/8 -> 4/4 event occurs halfway through this interval.
    assert c.between(1375, 1750, Unit.PULSES) == pulses(2)
    assert c.between(1375, 1750, Unit.QUARTERS) == quarters("3/2")
    assert c.offset(1750, pulses(-2)) == 1375


def test_negative_pickups_fractional_anchors_and_no_repeated_rounding() -> None:
    c = TempoMap(
        tempos=(TempoEvent("-1/3", "500/3"),),
        meters=(MeterEvent("-1/3", 8, 12),),
        extrapolate_before=True,
        extrapolate_after=True,
    )
    assert c.offset("-1/3", pulses(1)) == Fraction(497, 9)
    expr = at_ms("-1/3")
    for _ in range(300):
        expr += quarters("1/300")
    assert expr.resolve(c) == Fraction(499, 3)
    assert c.between("-1/3", "499/3", Unit.QUARTERS) == quarters(1)
    assert c.offset("-1/3", quarters(-3)) == Fraction(-1501, 3)
    assert (at_ms(0) + ms("1/3") + ms("1/3") + ms("1/3")).resolve() == 1


def test_anchor_direction_uses_correct_neighboring_rate() -> None:
    c = clock()
    assert c.offset(1000, quarters(-1)) == 500
    assert c.offset(1000, quarters(1)) == 1250
    assert c.offset(1500, pulses(-1)) == 1375
    assert c.offset(1500, pulses(1)) == 1750
    assert c.offset(-500, quarters(1)) == 0
    assert c.offset(1250, quarters(-1)) == 1000


def test_missing_clock_and_meter_refuse_even_zero_musical_requests() -> None:
    with pytest.raises(TimeDomainError, match="tempo map"):
        (at_ms(0) + quarters(0)).resolve()
    c = TempoMap(tempos=(TempoEvent(0, 500),), extrapolate_before=True, extrapolate_after=True)
    assert (at_ms(100) + ms(20)).resolve() == 120
    assert c.offset(0, quarters(1)) == 500
    with pytest.raises(TimeDomainError, match="meter"):
        c.offset(0, pulses(0))
    with pytest.raises(TimeDomainError, match="meter"):
        c.between(0, 0, Unit.PULSES)


def test_tempo_coverage_is_explicit_and_meter_state_persists_until_next_change() -> None:
    c = clock(before=False, after=False)
    assert c.offset(0, quarters(2)) == 1000
    assert c.offset(1000, quarters(-2)) == 0
    for start, duration in ((-1, quarters(0)), (0, quarters(-1)), (1000, quarters(1))):
        with pytest.raises(TimeDomainError, match="coverage"):
            c.offset(start, duration)
    with pytest.raises(TimeDomainError, match="coverage"):
        c.between(0, 1001, Unit.QUARTERS)
    # Elapsed operations need no musical coverage.
    assert c.offset(-100, ms(10000)) == 9900
    assert c.between(-100, 10000, Unit.MILLISECONDS) == ms(10100)
    early_meter = TempoMap(
        tempos=(TempoEvent(0, 500), TempoEvent(2000, 500)),
        meters=(MeterEvent(500, 6, 8), MeterEvent(1500, 6, 8)),
        extrapolate_before=False,
        extrapolate_after=False,
    )
    assert early_meter.offset(0, quarters(1)) == 500
    with pytest.raises(TimeDomainError, match="coverage"):
        early_meter.offset(0, pulses(1))
    assert early_meter.offset(1500, pulses(1)) == 1750
    with pytest.raises(TimeDomainError, match="coverage"):
        early_meter.offset(2000, pulses(1))
    constant_meter = TempoMap(
        tempos=(TempoEvent(0, 500), TempoEvent(2000, 250)),
        meters=(MeterEvent(0, 4, 4),),
        extrapolate_before=False,
        extrapolate_after=False,
    )
    assert constant_meter.offset(0, pulses(3)) == 1500
    assert constant_meter.between(0, 2000, Unit.PULSES) == pulses(4)


@pytest.mark.parametrize("before,after", [(True, False), (False, True)])
def test_extrapolation_sides_are_independent(before: bool, after: bool) -> None:
    c = clock(before=before, after=after)
    for value, allowed in ((-500, before), (1500, after)):
        if allowed:
            assert c.offset(value, quarters(0)) == value
        else:
            with pytest.raises(TimeDomainError):
                c.offset(value, quarters(0))


def test_duration_arithmetic_retains_units_and_requires_explicit_mixed_order() -> None:
    assert ms(2) + ms("1/2") == ms("5/2")
    assert quarters(2) - quarters("1/2") == quarters("3/2")
    assert 3 * pulses("1/3") == pulses(1)
    assert ms(10) / 4 == ms("5/2")
    with pytest.raises(TypeError, match="ordered"):
        ms(1) + quarters(1)
    with pytest.raises(TypeError):
        at_ms(1) + 1
    with pytest.raises(TypeError):
        at_ms(1) - at_ms(0)
    with pytest.raises(ZeroDivisionError):
        ms(1) / 0


@pytest.mark.parametrize("bad", [True, False, 0.1, float("inf"), float("nan"), None, [], {}])
def test_exact_time_refuses_ambiguous_numbers(
    bad: bool | dict[str, object] | float | list[object] | None,
) -> None:
    for factory in (at_ms, ms, quarters, pulses):
        with pytest.raises(TypeError):
            factory(bad)
    with pytest.raises(TypeError):
        TempoEvent(bad, 500)
    with pytest.raises(TypeError):
        TempoEvent(0, bad)


@pytest.mark.parametrize("bad", ["nan", "inf", "1/0", "nope"])
def test_invalid_rational_strings_are_actionable(bad: str) -> None:
    with pytest.raises(ValueError, match="finite rational"):
        ms(bad)


def test_validation_duplicates_types_and_policy() -> None:
    base = {"extrapolate_before": True, "extrapolate_after": True}
    with pytest.raises(ValueError, match="at least one"):
        TempoMap(tempos=(), **base)
    with pytest.raises(ValueError, match="Duplicate tempo"):
        TempoMap(tempos=(TempoEvent(0, 500), TempoEvent(0, 250)), **base)
    with pytest.raises(ValueError, match="Duplicate meter"):
        TempoMap(tempos=(TempoEvent(0, 500),), meters=(MeterEvent(0, 4, 4),) * 2, **base)
    with pytest.raises(ValueError, match="positive"):
        TempoEvent(0, 0)
    with pytest.raises(ValueError, match="positive"):
        TempoEvent(0, -1)
    for numerator, denominator in ((True, 4), (4, 4.0), (4, 0), (-1, 4)):
        with pytest.raises(ValueError, match="positive integers"):
            MeterEvent(0, numerator, denominator)
    with pytest.raises(TypeError, match="explicit booleans"):
        TempoMap(tempos=(TempoEvent(0, 500),), extrapolate_before=1, extrapolate_after=True)
    with pytest.raises(TypeError, match="tempo events"):
        TempoMap(tempos=({},), **base)
    with pytest.raises(TypeError, match="meter events"):
        TempoMap(tempos=(TempoEvent(0, 500),), meters=(0,), **base)
    with pytest.raises(TypeError, match="Unit"):
        Duration(1, "quarters")
    with pytest.raises(TypeError, match="Duration"):
        Instant(0, (1,))
    with pytest.raises(TypeError, match="Duration"):
        clock().offset(0, 1)
    with pytest.raises(TypeError, match="coordinate unit"):
        clock().between(0, 1, "quarters")


def test_definitions_own_immutable_tuples_and_sort_without_mutating_input() -> None:
    tempos = [TempoEvent(1000, 250), TempoEvent(0, 500)]
    meters = [MeterEvent(0, 6, 8)]
    offsets = [quarters(1)]
    instant = Instant(0, offsets)
    c = TempoMap(tempos=tempos, meters=meters, extrapolate_before=True, extrapolate_after=True)
    tempos.clear()
    meters.clear()
    offsets.clear()
    assert c.offset(0, quarters(3)) == 1250
    assert c.offset(0, pulses(1)) == 250
    assert instant.resolve(c) == 500
    with pytest.raises(FrozenInstanceError):
        c.tempos = ()
    with pytest.raises(FrozenInstanceError):
        instant.anchor_ms = 1
    assert hash(c) == hash(c)


def test_time_inspection_round_trip_is_exact_and_preserves_symbolic_order() -> None:
    original = at_ms("-1/3") + quarters("5/7") + ms(50) - pulses("2/9")
    data = json.loads(json.dumps(original.to_data()))
    assert data["anchor_ms"] == {"numerator": -1, "denominator": 3}
    assert [offset["unit"] for offset in data["offsets"]] == ["quarters", "milliseconds", "pulses"]
    restored = Instant.from_data(data)
    assert restored == original
    assert restored.resolve(clock()) == original.resolve(clock())
    data["offsets"].clear()
    assert len(restored.offsets) == 3


@pytest.mark.parametrize(
    "mutation",
    [
        lambda d: d.update(schema_version=2),
        lambda d: d.update(schema_version=True),
        lambda d: d.update(semantic_profile="legacy_v1"),
        lambda d: d.update(schema="other"),
        lambda d: d.update(unknown=1),
        lambda d: d.pop("anchor_ms"),
        lambda d: d.update(offsets={}),
        lambda d: d["offsets"][0].update(unit="beats"),
        lambda d: d["offsets"][0].update(unit=1),
        lambda d: d["offsets"][0].update(extra=1),
        lambda d: d["anchor_ms"].update(denominator=0),
        lambda d: d["anchor_ms"].update(denominator=-1),
        lambda d: d["anchor_ms"].update(denominator=True),
        lambda d: d["anchor_ms"].update(numerator=1.0),
        lambda d: d["anchor_ms"].update(extra=1),
        lambda d: d.update(anchor_ms="1/2"),
    ],
)
def test_unknown_time_schema_and_malformed_values_fail_closed(
    mutation: Callable[[dict[str, object]], object],
) -> None:
    data: dict[str, object] = dict((at_ms(0) + quarters(1)).to_data())
    mutation(data)
    with pytest.raises(ValueError):
        Instant.from_data(data)


def integrate_reference(
    tempos: Sequence[TempoEvent],
    meters: Sequence[MeterEvent],
    start: Fraction,
    end: Fraction,
    unit: Unit,
) -> Fraction:
    """Direct area sum over event intervals, independent of prepared inversion."""
    if end < start:
        return -integrate_reference(tempos, meters, end, start, unit)
    cuts = sorted({start, end} | {e.at_ms for e in (*tempos, *meters) if start < e.at_ms < end})
    total = Fraction(0)
    for left, right in pairwise(cuts):
        tempo = next((e for e in reversed(tempos) if e.at_ms <= left), tempos[0])
        rate = 1 / tempo.quarter_ms
        if unit is Unit.PULSES:
            meter = next((e for e in reversed(meters) if e.at_ms <= left), meters[0])
            rate *= Fraction(meter.denominator, 4)
        total += (right - left) * rate
    return total


def test_prepared_clock_against_independent_exact_integral_randomized() -> None:
    rng = Random(812901)
    comparisons = 0
    for _ in range(35):
        tempos = tuple(
            TempoEvent(Fraction(t, 7), Fraction(rng.randrange(1, 3000), 3))
            for t in sorted(rng.sample(range(-4000, 5000), 8))
        )
        meters = tuple(
            MeterEvent(Fraction(t, 11), rng.randrange(1, 10), rng.choice((2, 4, 8, 12)))
            for t in sorted(rng.sample(range(-4000, 5000), 5))
        )
        c = TempoMap(tempos=tempos, meters=meters, extrapolate_before=True, extrapolate_after=True)
        for start, end in [
            (Fraction(rng.randrange(-10000, 10000), 13), Fraction(rng.randrange(-10000, 10000), 17))
            for _ in range(20)
        ] + [(event.at_ms, event.at_ms) for event in (*tempos, *meters)]:
            for unit in (Unit.QUARTERS, Unit.PULSES):
                expected = integrate_reference(tempos, meters, start, end, unit)
                assert c.between(start, end, unit) == Duration(expected, unit)
                assert c.offset(start, Duration(expected, unit)) == end
                assert c.offset(end, Duration(-expected, unit)) == start
                comparisons += 3
    assert comparisons == 6930


def test_elapsed_offset_without_musical_map_is_not_a_musical_conversion() -> None:
    assert (at_ms(-100) + ms("1/7")).resolve() == Fraction(-699, 7)
    assert clock().between("-1/3", "2/3", Unit.MILLISECONDS) == ms(1)


def test_instant_rejects_invalid_clock_even_when_no_musical_offset_is_needed() -> None:
    for expression in (at_ms(0), at_ms(0) + ms(1), at_ms(0) + quarters(1)):
        with pytest.raises(TypeError, match="TempoMap"):
            expression.resolve("invalid")
