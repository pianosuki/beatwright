"""Exact affine maps between local clip clocks."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from fractions import Fraction
from typing import Self

from beatwright.model.temporal.clock import (
    Duration,
    Exact,
    Instant,
    TempoMap,
    TimeDomainError,
    Unit,
    exact,
)


class Side(StrEnum):
    """Side of a jump from which to sample a limit."""

    LEFT = "left"
    RIGHT = "right"


@dataclass(frozen=True, slots=True)
class ClockSample:
    """Source position, selected limit, and whether it is the source endpoint."""

    position: Duration
    side: Side
    terminal: bool

    def __post_init__(self: Self) -> None:
        if not isinstance(self.position, Duration) or self.position.unit not in (
            Unit.MILLISECONDS,
            Unit.QUARTERS,
        ):
            raise TypeError("Clock sample position must use milliseconds or quarter notes")
        if not isinstance(self.side, Side) or type(self.terminal) is not bool:
            raise TypeError("Clock sample requires a Side and a boolean terminal flag")


@dataclass(frozen=True, slots=True)
class ClipClock:
    """A half-open view into an unchanged source clock.

    Durations and positions use elapsed milliseconds or quarter-note coordinates. Default
    samples select point values. Explicit sides select directional limits. View endpoint point
    selections survive composition. The terminal flag marks the original source endpoint without
    overriding a selected side.
    """

    duration: Duration
    source_start: Fraction = Fraction(0)
    source_rate: Fraction = Fraction(1)
    source_extent: Fraction | None = None
    start_side: Side = Side.RIGHT
    end_side: Side = Side.RIGHT

    def __post_init__(self: Self) -> None:
        if not isinstance(self.duration, Duration) or self.duration.unit not in (
            Unit.MILLISECONDS,
            Unit.QUARTERS,
        ):
            raise TypeError("Clip duration must use milliseconds or quarter notes")
        if self.duration.value <= 0:
            raise ValueError("Clip duration must be positive")
        if not isinstance(self.start_side, Side) or not isinstance(self.end_side, Side):
            raise TypeError("Clip endpoint selections must be Side values")
        start = exact(self.source_start, "Source clock start")
        rate = exact(self.source_rate, "Source clock rate")
        extent = (
            self.duration.value
            if self.source_extent is None
            else exact(self.source_extent, "Source clock extent")
        )
        end = start + rate * self.duration.value
        if rate == 0 or extent <= 0 or min(start, end) < 0 or max(start, end) > extent:
            raise ValueError("Clip clock must map into a positive source extent with nonzero rate")
        object.__setattr__(self, "source_start", start)
        object.__setattr__(self, "source_rate", rate)
        object.__setattr__(self, "source_extent", extent)

    def _value(self: Self, position: Duration) -> Fraction:
        if not isinstance(position, Duration) or position.unit is not self.duration.unit:
            raise TypeError("Local coordinate must match the clip clock unit")
        return position.value

    def visible(self: Self, position: Duration) -> bool:
        """Check the half-open local visibility interval."""
        value = self._value(position)
        return 0 <= value < self.duration.value

    def sample(self: Self, position: Duration, *, side: Side | None = None) -> ClockSample:
        """Map a local position to the source, including the end of the interval."""
        value = self._value(position)
        if side is not None and not isinstance(side, Side):
            raise TypeError("Clock sample side must be a Side or None for its defined point")
        if not 0 <= value <= self.duration.value:
            raise TimeDomainError(
                "Clock sample is outside the clip, including its terminal endpoint"
            )
        source = self.source_start + value * self.source_rate
        mapped_side = side if side is not None else Side.RIGHT
        if self.source_rate < 0:
            mapped_side = Side.LEFT if mapped_side is Side.RIGHT else Side.RIGHT
        # Point values at view endpoints survive trim/reverse composition.
        # Internal right limits still reverse to left limits at source jumps.
        if side is None:
            if value == 0:
                mapped_side = self.start_side
            elif value == self.duration.value:
                mapped_side = self.end_side
        return ClockSample(
            Duration(source, self.duration.unit), mapped_side, source == self.source_extent
        )

    def reverse(self: Self) -> ClipClock:
        """Reverse traversal of the source interval and preserve endpoint selections."""
        return ClipClock(
            self.duration,
            self.source_start + self.duration.value * self.source_rate,
            -self.source_rate,
            self.source_extent,
            self.end_side,
            self.start_side,
        )

    def retime(self: Self, *, speed: Exact) -> ClipClock:
        """Change playback speed while preserving the sampled source interval."""
        speed = exact(speed, "Clip speed")
        if speed <= 0:
            raise ValueError("Clip speed must be positive. Use reverse() to reverse playback")
        return ClipClock(
            self.duration / speed,
            self.source_start,
            self.source_rate * speed,
            self.source_extent,
            self.start_side,
            self.end_side,
        )

    def trim(self: Self, *, start: Duration, end: Duration) -> ClipClock:
        """Select a positive subinterval and preserve its endpoint values."""
        first, last = self._value(start), self._value(end)
        if not 0 <= first < last <= self.duration.value:
            raise ValueError("Clip trim requires 0 <= start < end <= duration")
        return ClipClock(
            Duration(last - first, self.duration.unit),
            self.source_start + self.source_rate * first,
            self.source_rate,
            self.source_extent,
            self.sample(start).side,
            self.sample(end).side,
        )

    def place(self: Self, *, at: Instant, tempo: TempoMap | None = None) -> PlacedClock:
        """Resolve the clip's global window from a project-clock anchor."""
        return PlacedClock(self, at, tempo)


@dataclass(frozen=True, slots=True)
class PlacedClock:
    """Resolved destination anchor and exact global visibility window."""

    clip: ClipClock
    at: Instant
    tempo: TempoMap | None = None
    start_ms: Fraction = field(init=False)
    end_ms: Fraction = field(init=False)

    def __post_init__(self: Self) -> None:
        if not isinstance(self.clip, ClipClock) or not isinstance(self.at, Instant):
            raise TypeError("Placement requires a ClipClock and an Instant")
        if self.tempo is not None and not isinstance(self.tempo, TempoMap):
            raise TypeError("Placement tempo must be a TempoMap")
        start = self.at.resolve(self.tempo)
        if self.clip.duration.unit is Unit.MILLISECONDS:
            end = start + self.clip.duration.value
        elif self.tempo is None:
            raise TimeDomainError("A musical clip placement requires a tempo map")
        else:
            end = self.tempo.offset(start, self.clip.duration)
        object.__setattr__(self, "start_ms", start)
        object.__setattr__(self, "end_ms", end)

    def visible(self: Self, time_ms: Exact) -> bool:
        """Check the half-open visibility interval in global milliseconds."""
        time = exact(time_ms, "Global sample time")
        return self.start_ms <= time < self.end_ms

    def sample(self: Self, time_ms: Exact, *, side: Side | None = None) -> ClockSample:
        """Resolve a global time to a source sample, including the terminal instant."""
        time = exact(time_ms, "Global sample time")
        if not self.start_ms <= time <= self.end_ms:
            raise TimeDomainError("Global sample is outside the placed clip and terminal endpoint")
        if self.clip.duration.unit is Unit.MILLISECONDS:
            local = Duration(time - self.start_ms, Unit.MILLISECONDS)
        else:
            # Construction guarantees the map exists and covers both endpoints.
            assert self.tempo is not None
            local = self.tempo.between(self.start_ms, time, Unit.QUARTERS)
        return self.clip.sample(local, side=side)
