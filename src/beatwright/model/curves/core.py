"""Typed interval curves with exact sampling at boundaries."""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from enum import StrEnum
from fractions import Fraction
from typing import Self, cast, overload

from beatwright.model.curves.diagnostics import integer_text, path_text, rational_text
from beatwright.model.curves.values import Value, checked, compatible, interpolate
from beatwright.model.paths import parts
from beatwright.model.temporal import (
    ClipClock,
    ClockDomain,
    ClockSample,
    Duration,
    LocalInstant,
    PlacedClock,
    Side,
)
from beatwright.model.temporal.clock import Exact


@dataclass(frozen=True, slots=True)
class SourceSpan:
    """A project-relative file location for author-facing diagnostics."""

    path: str
    line: int
    column: int | None = None

    def __post_init__(self: Self) -> None:
        parts(self.path)
        if type(self.line) is not int or self.line < 1:
            raise ValueError("Source line must be a positive integer")
        if self.column is not None and (type(self.column) is not int or self.column < 1):
            raise ValueError("Source column must be a positive integer when supplied")

    def __str__(self: Self) -> str:
        suffix = f":{integer_text(self.column)}" if self.column is not None else ""
        return f"{path_text(self.path)}:{integer_text(self.line)}{suffix}"


class Ease(StrEnum):
    """Versioned interpolation curves shared with the evaluator."""

    LINEAR = "linear_v1"
    OUT_QUAD = "out_quad_v1"
    IN_QUINT = "in_quint_v1"
    OUT_QUINT = "out_quint_v1"
    IN_OUT_SINE = "in_out_sine_v1"

    def weights(self: Self, progress: Fraction) -> tuple[float, float]:
        """Return the two endpoint weights for exact progress in [0, 1]."""
        if type(progress) is not Fraction or not 0 <= progress <= 1:
            raise ValueError("Easing requires exact progress in [0,1]")
        if progress == 0:
            return 1.0, 0.0
        if progress == 1:
            return 0.0, 1.0
        p, q = float(progress), float(1 - progress)

        def out_quint(x: float, complement: float) -> float:
            return x * (5 + x * (-10 + x * (10 + x * (-5 + x)))) if x <= 0.5 else 1 - complement**5

        match self:
            case Ease.LINEAR:
                weights = q, p
            case Ease.OUT_QUAD:
                weights = q * q, p * (1 + q)
            case Ease.IN_QUINT:
                weights = out_quint(q, p), p**5
            case Ease.OUT_QUINT:
                weights = q**5, out_quint(p, q)
            case Ease.IN_OUT_SINE:
                weights = math.sin(math.pi * q / 2) ** 2, math.sin(math.pi * p / 2) ** 2
        if any(not math.isfinite(value) or value > 1 for value in weights):
            raise ArithmeticError("Interior easing evaluation exceeded the finite f64 unit range")
        if any(value <= 0 for value in weights):
            raise ArithmeticError("Interior easing progress or weight underflowed f64")
        return weights

    def evaluate(self: Self, progress: Fraction) -> float:
        """Return the eased contribution of the second endpoint."""
        return self.weights(progress)[1]


def _source(value: SourceSpan | None) -> None:
    if value is not None and not isinstance(value, SourceSpan):
        raise TypeError("Curve source must be a SourceSpan")


@dataclass(frozen=True, slots=True)
class Tween[T: Value]:
    """Interpolate between typed values during a positive local-clock interval."""

    start: LocalInstant
    end: LocalInstant
    from_value: T
    to_value: T
    ease: Ease
    source: SourceSpan | None = None

    def __post_init__(self: Self) -> None:
        if not isinstance(self.start, LocalInstant) or not isinstance(self.end, LocalInstant):
            raise TypeError("Tween endpoints must be LocalInstant values")
        if self.start.domain != self.end.domain:
            raise TypeError("Tween endpoints require the same local clock domain")
        if self.end.value <= self.start.value:
            raise ValueError(
                "Tween duration must be positive. Use Step for an instantaneous change"
            )
        compatible(self.from_value, self.to_value)
        if not isinstance(self.ease, Ease):
            raise TypeError("Tween easing must be an explicit Ease")
        _source(self.source)


@dataclass(frozen=True, slots=True)
class Step[T: Value]:
    """Set a typed value starting at one instant on the local clock."""

    start: LocalInstant
    value: T
    source: SourceSpan | None = None

    def __post_init__(self: Self) -> None:
        if not isinstance(self.start, LocalInstant):
            raise TypeError("Step time must be a LocalInstant")
        checked(self.value)
        _source(self.source)


@dataclass(frozen=True, slots=True)
class Curve[T: Value]:
    """A default value and its property writers on a single clock domain."""

    domain: ClockDomain
    default: T
    segments: tuple[Tween[T] | Step[T], ...] = ()

    def __post_init__(self: Self) -> None:
        if not isinstance(self.domain, ClockDomain):
            raise TypeError("Curve requires a ClockDomain")
        checked(self.default)
        segments = tuple(self.segments)
        for segment in segments:
            if type(segment) not in (Tween, Step):
                raise TypeError("Curve segments must be Tween or Step values")
            if segment.start.domain != self.domain:
                raise TypeError("Every curve segment must use its declared clock domain")
            value = segment.from_value if isinstance(segment, Tween) else segment.value
            compatible(self.default, value)
        object.__setattr__(self, "segments", segments)

    def prepare(self: Self) -> PreparedCurve[T]:
        """Validate write boundaries and index the curve for sampling."""
        return PreparedCurve(self)


class CurveConflict(ValueError):
    """Two property writers overlap or start at the same time."""

    def __init__(
        self: Self,
        reason: str,
        first: Tween[Value] | Step[Value],
        second: Tween[Value] | Step[Value],
    ) -> None:
        self.reason = reason
        self.first = first
        self.second = second
        self.sources = (first.source, second.source)
        descriptions = [
            str(s.source) if s.source else f"local {rational_text(s.start.value)}"
            for s in (first, second)
        ]
        super().__init__(f"{reason}: {descriptions[0]} conflicts with {descriptions[1]}")


class CurveArithmeticError(ArithmeticError):
    """An easing or interpolation failed at a specific local instant."""

    def __init__(
        self: Self, segment: Tween[Value], time: LocalInstant, reason: ArithmeticError
    ) -> None:
        self.segment = segment
        self.time = time
        self.source = segment.source
        location = str(segment.source) if segment.source else path_text(time.domain.id)
        super().__init__(
            f"Curve arithmetic at {location}, local {rational_text(time.value)}: {reason}"
        )


@dataclass(frozen=True, slots=True)
class Jump[T: Value]:
    """The unequal left and right limits at one property discontinuity."""

    at: LocalInstant
    left: T
    right: T

    def __post_init__(self: Self) -> None:
        if not isinstance(self.at, LocalInstant):
            raise TypeError("Jump location must be a LocalInstant")
        compatible(self.left, self.right)


@dataclass(frozen=True, slots=True)
class PreparedCurve[T: Value]:
    """An ordered, nonoverlapping curve ready for point and limit queries."""

    definition: Curve[T]
    segments: tuple[Tween[T] | Step[T], ...] = field(init=False)
    starts: tuple[Fraction, ...] = field(init=False)

    def __post_init__(self: Self) -> None:
        if not isinstance(self.definition, Curve):
            raise TypeError("Prepared curve requires a Curve definition")
        segments = tuple(sorted(self.definition.segments, key=lambda segment: segment.start.value))
        previous = None
        for segment in segments:
            if previous is not None:
                if previous.start == segment.start:
                    raise CurveConflict("Duplicate property writer start", previous, segment)
                if isinstance(previous, Tween) and previous.end.value > segment.start.value:
                    raise CurveConflict("Overlapping property writers", previous, segment)
            previous = segment
        object.__setattr__(self, "segments", segments)
        object.__setattr__(self, "starts", tuple(segment.start.value for segment in segments))

    def at(self: Self, time: LocalInstant, *, side: Side = Side.RIGHT) -> T:
        """Sample the curve, using the selected limit at a discontinuity."""
        if not isinstance(time, LocalInstant) or time.domain != self.definition.domain:
            raise TypeError("Curve sampling requires an instant in its own local clock domain")
        if not isinstance(side, Side):
            raise TypeError("Curve sample side must be a Side")
        search = bisect_left if side is Side.LEFT else bisect_right
        index = search(self.starts, time.value) - 1
        if index < 0:
            return self.definition.default
        segment = self.segments[index]
        if isinstance(segment, Step):
            return segment.value
        if time.value >= segment.end.value:
            return segment.to_value
        if segment.from_value == segment.to_value:
            return segment.from_value
        progress = (time.value - segment.start.value) / (segment.end.value - segment.start.value)
        try:
            return cast(
                T, interpolate(segment.from_value, segment.to_value, segment.ease.weights(progress))
            )
        except ArithmeticError as error:
            raise CurveArithmeticError(segment, time, error) from error

    @overload
    def bind(self: Self, clock: ClipClock, *, destination: ClockDomain) -> BoundLocalCurve[T]: ...

    @overload
    def bind(self: Self, clock: PlacedClock) -> BoundPlacedCurve[T]: ...

    def bind(
        self: Self, clock: ClipClock | PlacedClock, *, destination: ClockDomain | None = None
    ) -> BoundLocalCurve[T] | BoundPlacedCurve[T]:
        """Sample through a clip clock in another local domain or in global time."""
        if isinstance(clock, ClipClock):
            if destination is None:
                raise TypeError("Local clock binding requires an explicit destination ClockDomain")
            return BoundLocalCurve(self, clock, destination)
        if isinstance(clock, PlacedClock):
            if destination is not None:
                raise TypeError(
                    "Placed clock queries require global milliseconds and reject a local destination"
                )
            return BoundPlacedCurve(self, clock)
        raise TypeError("Curve binding requires a ClipClock or PlacedClock")

    def jumps(self: Self) -> tuple[Jump[T], ...]:
        """List discontinuities in chronological order."""
        boundaries = {segment.start.value for segment in self.segments}
        boundaries.update(
            segment.end.value for segment in self.segments if isinstance(segment, Tween)
        )
        result = []
        for value in sorted(boundaries):
            time = self.definition.domain.at(value)
            left, right = self.at(time, side=Side.LEFT), self.at(time)
            if left != right:
                result.append(Jump(time, left, right))
        return tuple(result)


def _binding[T: Value](
    curve: PreparedCurve[T], clock: ClipClock | PlacedClock, kind: type[ClipClock | PlacedClock]
) -> None:
    if not isinstance(curve, PreparedCurve) or not isinstance(clock, kind):
        raise TypeError(f"Curve binding requires a PreparedCurve and {kind.__name__}")
    clip = clock.clip if isinstance(clock, PlacedClock) else clock
    if clip.duration.unit is not curve.definition.domain.unit:
        raise TypeError("Bound clip unit must match the curve clock domain")


def _sample[T: Value](curve: PreparedCurve[T], sample: ClockSample) -> T:
    return curve.at(curve.definition.domain.at(sample.position.value), side=sample.side)


@dataclass(frozen=True, slots=True)
class BoundLocalCurve[T: Value]:
    """A prepared curve queried in the destination clip's local clock."""

    curve: PreparedCurve[T]
    clock: ClipClock
    destination: ClockDomain

    def __post_init__(self: Self) -> None:
        _binding(self.curve, self.clock, ClipClock)
        if not isinstance(self.destination, ClockDomain):
            raise TypeError("Local binding requires a destination ClockDomain")
        source = self.curve.definition.domain
        if self.destination == source or self.destination.unit is not source.unit:
            raise TypeError(
                "Local destination must be distinct from source and use the same clock unit"
            )

    def at(self: Self, time: LocalInstant, *, side: Side | None = None) -> T:
        """Map the destination instant to the source before sampling."""
        if not isinstance(time, LocalInstant) or time.domain != self.destination:
            raise TypeError("Bound local query requires an instant in its destination clock domain")
        position = Duration(time.value, time.domain.unit)
        return _sample(self.curve, self.clock.sample(position, side=side))


@dataclass(frozen=True, slots=True)
class BoundPlacedCurve[T: Value]:
    """A prepared curve queried in global project milliseconds."""

    curve: PreparedCurve[T]
    clock: PlacedClock

    def __post_init__(self: Self) -> None:
        _binding(self.curve, self.clock, PlacedClock)

    def at(self: Self, time_ms: Exact, *, side: Side | None = None) -> T:
        """Map a global instant through the placed clip and sample its source curve."""
        return _sample(self.curve, self.clock.sample(time_ms, side=side))
