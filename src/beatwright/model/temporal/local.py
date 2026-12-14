"""Tagged exact local instants, separate from durations and global anchors."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Self

from beatwright.model.temporal.clock import Duration, Exact, Unit, exact


@dataclass(frozen=True, slots=True)
class ClockDomain:
    """A named local clock measured in milliseconds or quarter notes."""

    id: str
    unit: Unit

    def __post_init__(self: Self) -> None:
        if type(self.id) is not str or not self.id or self.id.strip() != self.id:
            raise ValueError(
                "Clock domain requires a nonempty stable ID without surrounding whitespace"
            )
        if self.unit not in (Unit.MILLISECONDS, Unit.QUARTERS) or not isinstance(self.unit, Unit):
            raise TypeError("Local clocks use Unit.MILLISECONDS or Unit.QUARTERS")

    def at(self: Self, value: Exact) -> LocalInstant:
        """Create an exact position in this domain."""
        return LocalInstant(self, exact(value, "Local instant"))


@dataclass(frozen=True, slots=True)
class LocalInstant:
    """A position tied to one local clock domain."""

    domain: ClockDomain
    value: Fraction

    def __post_init__(self: Self) -> None:
        if not isinstance(self.domain, ClockDomain):
            raise TypeError("Local instant requires a ClockDomain")
        object.__setattr__(self, "value", exact(self.value, "Local instant"))

    def __add__(self: Self, duration: Duration) -> LocalInstant:
        if not isinstance(duration, Duration):
            return NotImplemented
        if duration.unit is not self.domain.unit:
            raise TypeError("Local offset must use the clock domain's unit")
        return self.domain.at(self.value + duration.value)

    def __sub__(self: Self, other: Duration | LocalInstant) -> LocalInstant | Duration:
        if isinstance(other, Duration):
            return self + -other
        if isinstance(other, LocalInstant):
            if self.domain != other.domain:
                raise TypeError("Local instant distance requires the same clock domain")
            return Duration(self.value - other.value, self.domain.unit)
        return NotImplemented
