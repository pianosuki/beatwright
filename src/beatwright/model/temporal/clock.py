"""Exact, ordered time operations and prepared monotone musical coordinates."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from fractions import Fraction
from itertools import pairwise
from typing import Literal, Self, TypedDict

Exact = int | str | Fraction


class _RationalData(TypedDict):
    numerator: int
    denominator: int


class _OffsetData(TypedDict):
    unit: str
    value: _RationalData


class _InstantData(TypedDict):
    schema: Literal["beatwright.time_expression"]
    schema_version: Literal[1]
    semantic_profile: Literal["exact_time_v2"]
    anchor_ms: _RationalData
    offsets: list[_OffsetData]


def exact(value: Exact, name: str) -> Fraction:
    """Accept exact quantities and require callers to convert floats explicitly."""
    if type(value) is Fraction:
        return value
    if type(value) not in (int, str):
        raise TypeError(f"{name} requires an integer, rational string or Fraction")
    try:
        return Fraction(value)
    except (ValueError, ZeroDivisionError) as error:
        raise ValueError(f"{name} requires a finite rational value") from error


class TimeDomainError(ValueError):
    """A requested musical operation has no declared clock coverage."""


class Unit(StrEnum):
    """Units supported by exact durations and clocks."""

    MILLISECONDS = "milliseconds"
    QUARTERS = "quarters"
    PULSES = "pulses"


@dataclass(frozen=True, slots=True)
class Duration:
    """A signed distance in one unit, independent of any starting instant."""

    value: Fraction
    unit: Unit

    def __post_init__(self: Self) -> None:
        object.__setattr__(self, "value", exact(self.value, "Duration"))
        if not isinstance(self.unit, Unit):
            raise TypeError("Duration unit must be a Unit")

    def __add__(self: Self, other: Duration) -> Duration:
        if not isinstance(other, Duration):
            return NotImplemented
        if self.unit is not other.unit:
            raise TypeError("Different duration units require ordered offsets on an Instant")
        return Duration(self.value + other.value, self.unit)

    def __sub__(self: Self, other: Duration) -> Duration:
        if not isinstance(other, Duration):
            return NotImplemented
        return self + -other

    def __neg__(self: Self) -> Duration:
        return Duration(-self.value, self.unit)

    def __mul__(self: Self, factor: Exact) -> Duration:
        return Duration(self.value * exact(factor, "Duration factor"), self.unit)

    __rmul__ = __mul__

    def __truediv__(self: Self, divisor: Exact) -> Duration:
        return Duration(self.value / exact(divisor, "Duration divisor"), self.unit)


def ms(value: Exact) -> Duration:
    """Create an exact millisecond duration."""
    return Duration(exact(value, "Milliseconds"), Unit.MILLISECONDS)


def quarters(value: Exact) -> Duration:
    """Measure a duration in quarter notes, regardless of meter."""
    return Duration(exact(value, "Quarter notes"), Unit.QUARTERS)


def pulses(value: Exact) -> Duration:
    """Measure a duration in the written denominator note of the current meter."""
    return Duration(exact(value, "Written pulses"), Unit.PULSES)


@dataclass(frozen=True, slots=True)
class Instant:
    """Global millisecond anchor followed by ordered, unsimplified offsets."""

    anchor_ms: Fraction
    offsets: tuple[Duration, ...] = ()

    def __post_init__(self: Self) -> None:
        object.__setattr__(self, "anchor_ms", exact(self.anchor_ms, "Instant anchor"))
        offsets = tuple(self.offsets)
        if any(not isinstance(offset, Duration) for offset in offsets):
            raise TypeError("Instant offsets must be Duration values")
        object.__setattr__(self, "offsets", offsets)

    def __add__(self: Self, offset: Duration) -> Instant:
        if not isinstance(offset, Duration):
            return NotImplemented
        return Instant(self.anchor_ms, (*self.offsets, offset))

    def __sub__(self: Self, offset: Duration) -> Instant:
        if not isinstance(offset, Duration):
            return NotImplemented
        return self + -offset

    def resolve(self: Self, clock: TempoMap | None = None) -> Fraction:
        """Apply offsets in order and return an exact millisecond position.

        Raises:
            TimeDomainError: A musical offset has no clock or falls outside its coverage.
        """
        if clock is not None and not isinstance(clock, TempoMap):
            raise TypeError("Instant clock must be a TempoMap")
        position = self.anchor_ms
        for offset in self.offsets:
            if offset.unit is Unit.MILLISECONDS:
                position += offset.value
            elif clock is None:
                raise TimeDomainError(f"Resolving {offset.unit.value} requires a tempo map")
            else:
                position = clock.offset(position, offset)
        return position

    def to_data(self: Self) -> _InstantData:
        """Serialize the anchor and ordered offsets for time-expression inspection."""
        return {
            "schema": "beatwright.time_expression",
            "schema_version": 1,
            "semantic_profile": "exact_time_v2",
            "anchor_ms": _fraction_data(self.anchor_ms),
            "offsets": [
                {"unit": offset.unit.value, "value": _fraction_data(offset.value)}
                for offset in self.offsets
            ],
        }

    @classmethod
    def from_data(cls: type[Self], data: object) -> Self:
        """Read a versioned time expression without rounding its rational values."""
        data = _fields(
            data, {"schema", "schema_version", "semantic_profile", "anchor_ms", "offsets"}
        )
        if (
            data["schema"] != "beatwright.time_expression"
            or type(data["schema_version"]) is not int
            or data["schema_version"] != 1
            or data["semantic_profile"] != "exact_time_v2"
        ):
            raise ValueError("Unsupported time-expression schema or semantic profile")
        raw_offsets = data["offsets"]
        if type(raw_offsets) is not list:
            raise ValueError("Time-expression offsets must be an array")
        offsets: list[Duration] = []
        for raw_item in raw_offsets:
            item = _fields(raw_item, {"unit", "value"})
            if type(item["unit"]) is not str:
                raise ValueError("Time-expression unit must be a string")
            offsets.append(Duration(_read_fraction(item["value"]), Unit(item["unit"])))
        return cls(_read_fraction(data["anchor_ms"]), tuple(offsets))


def at_ms(value: Exact) -> Instant:
    """Anchor an instant to exact milliseconds on the project clock."""
    return Instant(exact(value, "Instant"))


def _fields(value: object, names: set[str]) -> dict[str, object]:
    if type(value) is not dict or value.keys() != names:
        raise ValueError(f"Expected exactly the time-expression fields {', '.join(sorted(names))}")
    return value


def _fraction_data(value: Fraction) -> _RationalData:
    return {"numerator": value.numerator, "denominator": value.denominator}


def _read_fraction(value: object) -> Fraction:
    fields = _fields(value, {"numerator", "denominator"})
    numerator, denominator = fields["numerator"], fields["denominator"]
    if type(numerator) is not int or type(denominator) is not int or denominator <= 0:
        raise ValueError(
            "Time rational requires an integer numerator and positive integer denominator"
        )
    return Fraction(numerator, denominator)


@dataclass(frozen=True, slots=True)
class TempoEvent:
    """Set the quarter-note duration from an exact millisecond anchor."""

    at_ms: Fraction
    quarter_ms: Fraction

    def __post_init__(self: Self) -> None:
        object.__setattr__(self, "at_ms", exact(self.at_ms, "Tempo anchor"))
        object.__setattr__(self, "quarter_ms", exact(self.quarter_ms, "Quarter duration"))
        if self.quarter_ms <= 0:
            raise ValueError("Quarter duration must be positive")


@dataclass(frozen=True, slots=True)
class MeterEvent:
    """Set the written time signature from an exact millisecond anchor."""

    at_ms: Fraction
    numerator: int
    denominator: int

    def __post_init__(self: Self) -> None:
        object.__setattr__(self, "at_ms", exact(self.at_ms, "Meter anchor"))
        if (
            type(self.numerator) is not int
            or type(self.denominator) is not int
            or self.numerator < 1
            or self.denominator < 1
        ):
            raise ValueError("Meter numerator and denominator must be positive integers")


@dataclass(frozen=True, slots=True)
class _Axis:
    times: tuple[Fraction, ...]
    rates: tuple[Fraction, ...]  # Coordinate units per elapsed millisecond.
    positions: tuple[Fraction, ...] = field(init=False)

    def __post_init__(self: Self) -> None:
        positions = [Fraction(0)]
        for i in range(1, len(self.times)):
            positions.append(
                positions[-1] + (self.times[i] - self.times[i - 1]) * self.rates[i - 1]
            )
        object.__setattr__(self, "positions", tuple(positions))

    def coordinate(self: Self, time: Fraction) -> Fraction:
        i = max(0, bisect_right(self.times, time) - 1)
        return self.positions[i] + (time - self.times[i]) * self.rates[i]

    def time(self: Self, coordinate: Fraction) -> Fraction:
        i = max(0, bisect_right(self.positions, coordinate) - 1)
        return self.times[i] + (coordinate - self.positions[i]) / self.rates[i]


@dataclass(frozen=True, slots=True, kw_only=True)
class TempoMap:
    """Exact musical distances across tempo and meter changes.

    Extrapolation policy must be supplied explicitly. Without it, operations stay
    within the first/last tempo anchors. Meter state persists until its next event.
    """

    tempos: tuple[TempoEvent, ...]
    meters: tuple[MeterEvent, ...] = ()
    extrapolate_before: bool
    extrapolate_after: bool
    _quarters: _Axis = field(init=False, repr=False, compare=False)
    _pulses: _Axis | None = field(init=False, repr=False, compare=False)

    def __post_init__(self: Self) -> None:
        if type(self.extrapolate_before) is not bool or type(self.extrapolate_after) is not bool:
            raise TypeError("Tempo extrapolation policies must be explicit booleans")
        tempos = _events(self.tempos, TempoEvent, "tempo")
        meters = _events(self.meters, MeterEvent, "meter")
        if not tempos:
            raise ValueError("A tempo map requires at least one tempo event")
        object.__setattr__(self, "tempos", tempos)
        object.__setattr__(self, "meters", meters)
        object.__setattr__(
            self,
            "_quarters",
            _Axis(tuple(t.at_ms for t in tempos), tuple(1 / t.quarter_ms for t in tempos)),
        )
        pulse_axis = None
        if meters:
            # Tempo and meter both affect pulse rate. Meter changes leave the quarter
            # coordinate continuous and add no bar anchors.
            knots = tuple(sorted({t.at_ms for t in tempos} | {m.at_ms for m in meters}))
            tempo_times = tuple(t.at_ms for t in tempos)
            meter_times = tuple(m.at_ms for m in meters)
            rates = []
            for time in knots:
                tempo = tempos[max(0, bisect_right(tempo_times, time) - 1)]
                meter = meters[max(0, bisect_right(meter_times, time) - 1)]
                rates.append(Fraction(meter.denominator, 4) / tempo.quarter_ms)
            pulse_axis = _Axis(knots, tuple(rates))
        object.__setattr__(self, "_pulses", pulse_axis)

    def _axis(self: Self, unit: Unit) -> _Axis:
        if unit is Unit.QUARTERS:
            return self._quarters
        if unit is Unit.PULSES:
            if self._pulses is None:
                raise TimeDomainError("Written-pulse operations require explicit meter events")
            return self._pulses
        raise TypeError("Musical coordinate unit must be Unit.QUARTERS or Unit.PULSES")

    def _coverage(self: Self, time: Fraction, unit: Unit) -> None:
        if not self.extrapolate_before and time < self.tempos[0].at_ms:
            raise TimeDomainError(f"{unit.value} operation precedes declared tempo coverage")
        if not self.extrapolate_after and time > self.tempos[-1].at_ms:
            raise TimeDomainError(f"{unit.value} operation exceeds declared tempo coverage")
        if unit is Unit.PULSES and not self.extrapolate_before and time < self.meters[0].at_ms:
            raise TimeDomainError("Written-pulse operation precedes declared meter coverage")

    def offset(self: Self, start_ms: Exact, duration: Duration) -> Fraction:
        """Move by a signed duration through the covered tempo and meter segments."""
        if not isinstance(duration, Duration):
            raise TypeError("Clock offset requires a Duration")
        start = exact(start_ms, "Offset origin")
        if duration.unit is Unit.MILLISECONDS:
            return start + duration.value
        axis = self._axis(duration.unit)
        self._coverage(start, duration.unit)
        result = axis.time(axis.coordinate(start) + duration.value)
        self._coverage(result, duration.unit)
        return result

    def between(self: Self, start_ms: Exact, end_ms: Exact, unit: Unit) -> Duration:
        """Measure signed distance between two anchors in the requested unit."""
        start, end = exact(start_ms, "Distance start"), exact(end_ms, "Distance end")
        if unit is Unit.MILLISECONDS:
            return ms(end - start)
        axis = self._axis(unit)
        self._coverage(start, unit)
        self._coverage(end, unit)
        return Duration(axis.coordinate(end) - axis.coordinate(start), unit)


def _events[T: TempoEvent | MeterEvent](
    values: Sequence[T], kind: type[T], name: str
) -> tuple[T, ...]:
    result = tuple(values)
    if any(not isinstance(value, kind) for value in result):
        raise TypeError(f"Expected {name} events")
    result = tuple(sorted(result, key=lambda value: value.at_ms))
    if any(a.at_ms == b.at_ms for a, b in pairwise(result)):
        raise ValueError(f"Duplicate {name} anchor")
    return result
