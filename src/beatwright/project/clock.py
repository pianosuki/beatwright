"""Format-independent musical clock with exact rational beat arithmetic."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal, NotRequired, Self, TypedDict

SNAP_DIVISORS = (1, 2, 3, 4, 6, 8, 12, 16)

type RationalInput = str | int | float | Fraction
type GridKind = Literal[
    "bar", "beat", "half", "quarter", "eighth", "sixteenth", "triplet", "triplet-sub"
]


class _TempoInput(TypedDict):
    start_ms: RationalInput
    quarter_ms: RationalInput
    numerator: NotRequired[str | int]
    denominator: NotRequired[str | int]


class TempoRecord(TypedDict):
    """Serialized tempo anchor with exact rational strings for millisecond values."""

    start_ms: str
    quarter_ms: str
    numerator: int
    denominator: int


class GridTick(TypedDict):
    """Rounded millisecond position and rhythmic rank of a grid point."""

    time_ms: int
    kind: GridKind


def rational(value: RationalInput) -> Fraction:
    """Parse an exact fraction from the value's string representation."""
    return Fraction(str(value))


def round_ms(value: Fraction) -> int:
    """Nearest integer millisecond, half away from zero."""
    if value < 0:
        return -round_ms(-value)
    return (2 * value.numerator + value.denominator) // (2 * value.denominator)


@dataclass(frozen=True)
class TempoChange:
    """Start a tempo and meter segment at an exact millisecond position."""

    start_ms: Fraction
    quarter_ms: Fraction
    numerator: int = 4
    denominator: int = 4

    def __post_init__(self: Self) -> None:
        object.__setattr__(self, "start_ms", rational(self.start_ms))
        object.__setattr__(self, "quarter_ms", rational(self.quarter_ms))
        if self.quarter_ms <= 0 or self.numerator < 1 or self.denominator < 1:
            raise ValueError("Tempo duration and time signature values must be positive")

    @property
    def pulse_ms(self: Self) -> Fraction:
        """Duration of one written denominator note (e.g. eighth in 6/8)."""
        return self.quarter_ms * 4 / self.denominator

    def to_dict(self: Self) -> TempoRecord:
        """Serialize timing without rounding either millisecond value."""
        return {
            "start_ms": str(self.start_ms),
            "quarter_ms": str(self.quarter_ms),
            "numerator": self.numerator,
            "denominator": self.denominator,
        }

    @classmethod
    def from_dict(cls: type[Self], data: _TempoInput | TempoRecord) -> Self:
        """Read a tempo anchor, using 4/4 when meter fields are omitted."""
        return cls(
            rational(data["start_ms"]),
            rational(data["quarter_ms"]),
            int(data.get("numerator", 4)),
            int(data.get("denominator", 4)),
        )


class MusicalClock:
    """Resolve beat positions from tempo anchors that each start a new bar."""

    def __init__(self: Self, changes: Sequence[TempoChange]) -> None:
        self.changes = sorted(changes, key=lambda c: c.start_ms)
        if not self.changes or len({c.start_ms for c in self.changes}) != len(self.changes):
            raise ValueError("Expected one or more tempo changes at distinct times")
        self.starts = [c.start_ms for c in self.changes]

    def change_at(self: Self, time_ms: int | Fraction) -> TempoChange:
        """Return the active anchor, extending the first tempo backward."""
        return self.changes[max(0, bisect_right(self.starts, rational(time_ms)) - 1)]

    def offset_beats(self: Self, time_ms: int | Fraction, beats: str | int | Fraction) -> int:
        """Move by written meter pulses across tempo and meter changes."""
        position = rational(time_ms)
        amount = rational(beats)
        if amount == 0:
            return round_ms(position)
        direction = 1 if amount > 0 else -1
        remaining = abs(amount)
        while remaining:
            if direction > 0:
                index = max(0, bisect_right(self.starts, position) - 1)
                boundary = self.starts[index + 1] if index + 1 < len(self.starts) else None
            else:
                index = max(0, bisect_left(self.starts, position) - 1)
                boundary = self.starts[index] if index > 0 else None
            pulse = self.changes[index].pulse_ms
            until_boundary = abs(boundary - position) / pulse if boundary is not None else None
            if boundary is not None and until_boundary is not None and remaining >= until_boundary:
                position = boundary
                remaining -= until_boundary
            else:
                position += direction * remaining * pulse
                break
        return round_ms(position)

    def beats_between(self: Self, start_ms: int | Fraction, end_ms: int | Fraction) -> Fraction:
        """Exact signed written-pulse distance across tempo anchors."""
        start, end = rational(start_ms), rational(end_ms)
        if end < start:
            return -self.beats_between(end, start)
        total = Fraction(0)
        while start < end:
            index = max(0, bisect_right(self.starts, start) - 1)
            boundary = self.starts[index + 1] if index + 1 < len(self.starts) else None
            next_time = min(end, boundary) if boundary is not None else end
            total += (next_time - start) / self.changes[index].pulse_ms
            start = next_time
        return total

    def snap(self: Self, time_ms: int | Fraction, divisor: int = 2) -> int:
        """Snap to the nearest pulse subdivision, breaking ties toward the earlier point."""
        if divisor < 1:
            raise ValueError("Snap divisor must be positive")
        time = rational(time_ms)
        choices: set[Fraction] = set()
        for i, change in enumerate(self.changes):
            end = self.changes[i + 1].start_ms if i + 1 < len(self.changes) else None
            step = change.pulse_ms / divisor
            n = round_ms((time - change.start_ms) / step)
            for j in range(n - 2, n + 3):
                candidate = change.start_ms + j * step
                if (i == 0 or candidate >= change.start_ms) and (end is None or candidate < end):
                    choices.add(candidate)
            choices.add(change.start_ms)
        return round_ms(min(choices, key=lambda candidate: (abs(candidate - time), candidate)))

    def step(self: Self, time_ms: int, direction: int, divisor: int = 2) -> int:
        """Return the next or previous distinct grid timestamp.

        Args:
            time_ms: Starting time in milliseconds.
            direction: Use 1 to move forward or -1 to move backward.
            divisor: Subdivisions of each pulse. Supported values are 1, 2, 3, 4, 6, 8, 12, and 16.
        """
        if direction not in (-1, 1) or divisor not in SNAP_DIVISORS:
            raise ValueError(
                "Direction must be -1 or 1, and divisor must be 1, 2, 3, 4, 6, 8, 12, or 16"
            )
        time = rational(time_ms)
        choices: list[Fraction] = []
        for i, change in enumerate(self.changes):
            end = self.changes[i + 1].start_ms if i + 1 < len(self.changes) else None
            step = change.pulse_ms / divisor
            n = (time - change.start_ms) // step
            for j in range(n - 2, n + 4):
                candidate = change.start_ms + j * step
                if (
                    (i == 0 or candidate >= change.start_ms)
                    and (end is None or candidate < end)
                    and direction * (round_ms(candidate) - time_ms) > 0
                ):
                    choices.append(candidate)
            if direction * (round_ms(change.start_ms) - time_ms) > 0:
                choices.append(change.start_ms)
        if not choices:
            raise ValueError("No grid point exists in that direction")
        return round_ms(min(choices) if direction > 0 else max(choices))

    def ticks(self: Self, start_ms: int, end_ms: int, divisor: int = 2) -> list[GridTick]:
        """List labeled grid points within the inclusive time window."""
        if divisor not in SNAP_DIVISORS:
            raise ValueError("Supported divisors are 1, 2, 3, 4, 6, 8, 12, 16")
        ticks: list[GridTick] = []
        for i, change in enumerate(self.changes):
            start = max(rational(start_ms), change.start_ms) if i else rational(start_ms)
            end = (
                min(rational(end_ms), self.changes[i + 1].start_ms)
                if i + 1 < len(self.changes)
                else rational(end_ms)
            )
            step = change.pulse_ms / divisor
            n = (start - change.start_ms) // step
            while change.start_ms + n * step < start:
                n += 1
            while change.start_ms + n * step <= end:
                at = change.start_ms + n * step
                if i + 1 == len(self.changes) or at < self.changes[i + 1].start_ms:
                    kind: GridKind
                    if n % divisor == 0:
                        kind = "bar" if (n // divisor) % change.numerator == 0 else "beat"
                    elif divisor % 3 == 0:
                        kind = "triplet-sub" if divisor == 12 and n % 2 else "triplet"
                    elif divisor >= 2 and n % (divisor // 2) == 0:
                        kind = "half"
                    elif divisor >= 4 and n % (divisor // 4) == 0:
                        kind = "quarter"
                    elif divisor >= 8 and n % (divisor // 8) == 0:
                        kind = "eighth"
                    else:
                        kind = "sixteenth"
                    ticks.append({"time_ms": round_ms(at), "kind": kind})
                n += 1
        return ticks

    def steps(self: Self, time_ms: int, count: int, divisor: int = 2) -> int:
        """Move several grid points with one exact clock request."""
        if type(count) is not int or count == 0 or abs(count) > 128:
            raise ValueError("Step count must be a nonzero integer in -128..128")
        direction = 1 if count > 0 else -1
        for _ in range(abs(count)):
            time_ms = self.step(time_ms, direction, divisor)
        return time_ms
