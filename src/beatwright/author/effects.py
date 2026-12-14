"""Build a curve from a function of time or a table of keyframes."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from fractions import Fraction
from itertools import pairwise

from beatwright.author import Curve, Ease, Instant, LocalInstant, Step, Tween, at_ms
from beatwright.model.animation import PropertyValue
from beatwright.model.curves import Angle, Color


def _milliseconds(instant: Instant | LocalInstant) -> Fraction:
    if not isinstance(instant, Instant):
        raise TypeError("Effects require a global Instant from at_ms or ctx.offset_beats")
    return instant.resolve()


def _distance(left: PropertyValue, right: PropertyValue) -> float:
    if isinstance(left, Color) and isinstance(right, Color):
        return max(
            abs(left.r - right.r),
            abs(left.g - right.g),
            abs(left.b - right.b),
            abs(left.a - right.a),
        )
    if isinstance(left, Angle) and isinstance(right, Angle):
        return abs(left.radians - right.radians)
    if isinstance(left, tuple) and isinstance(right, tuple):
        return max(abs(a - b) for a, b in zip(left, right, strict=True))
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return abs(float(left) - float(right))
    raise TypeError("Effects require numbers, vectors, angles or colors")


def _blend(left: PropertyValue, right: PropertyValue, first: float, second: float) -> PropertyValue:
    if isinstance(left, Color) and isinstance(right, Color):
        return Color(
            left.r * first + right.r * second,
            left.g * first + right.g * second,
            left.b * first + right.b * second,
            left.a * first + right.a * second,
            left.space,
        )
    if isinstance(left, Angle) and isinstance(right, Angle):
        return Angle(left.radians * first + right.radians * second)
    if isinstance(left, tuple) and isinstance(right, tuple):
        return (
            left[0] * first + right[0] * second,
            left[1] * first + right[1] * second,
        )
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return float(left) * first + float(right) * second
    raise TypeError("Effects require numbers, vectors, angles or colors")


def _simplify(
    times: list[Fraction],
    values: list[PropertyValue],
    tolerance: float,
    required: Iterable[int] = (),
) -> list[int]:
    keep = {0, len(times) - 1, *required}
    pending = list(pairwise(sorted(keep)))
    # Repeated cuts at one end of a zigzag otherwise rescan a quadratic
    # number of samples. Keeping an unfinished span preserves the bound.
    remaining = 64 * len(times)
    while pending:
        first, last = pending.pop()
        if last - first < 2:
            continue
        work = last - first - 1
        if work > remaining:
            keep.update(range(first + 1, last))
            continue
        remaining -= work
        span = times[last] - times[first]
        worst = -1.0
        index = first
        for position in range(first + 1, last):
            progress = float((times[position] - times[first]) / span) if span else 0.0
            expected = _blend(values[first], values[last], 1.0 - progress, progress)
            error = _distance(values[position], expected)
            if error > worst:
                worst, index = error, position
        if worst > tolerance:
            keep.add(index)
            pending.extend(((first, index), (index, last)))
    return sorted(keep)


def sample(
    start: Instant,
    end: Instant,
    function: Callable[[Fraction], PropertyValue],
    *,
    tolerance: float = 1.15,
    step_ms: int = 32,
    anchors: Iterable[Instant] = (),
) -> Curve:
    """Fit linear segments to a function of exact milliseconds.

    The tolerance applies at sampled times. The fit keeps both endpoints
    and every interior anchor at their sampled values.
    """
    if not callable(function):
        raise TypeError("sample requires a function of milliseconds")
    if step_ms < 1:
        raise ValueError("step_ms must be positive")
    if tolerance < 0:
        raise ValueError("tolerance must not be negative")
    begin, finish = _milliseconds(start), _milliseconds(end)
    if finish < begin:
        raise ValueError("sample end must not precede start")
    times = {begin, finish}
    position = begin
    while position < finish:
        position = min(finish, position + step_ms)
        times.add(position)
    pinned = {t for anchor in anchors if begin < (t := _milliseconds(anchor)) < finish}
    ordered = sorted(times | pinned)
    values = [function(moment) for moment in ordered]
    required = (index for index, time in enumerate(ordered) if time in pinned)
    keep = _simplify(ordered, values, tolerance, required)
    segments = tuple(
        Tween(
            at_ms(ordered[first]),
            at_ms(ordered[last]),
            values[first],
            values[last],
        )
        for first, last in pairwise(keep)
    )
    return Curve(values[keep[0]], segments)


def keyframes(
    points: Sequence[tuple[Instant, PropertyValue]],
    *,
    ease: Ease = Ease.LINEAR,
) -> Curve:
    """Build a curve from one or more time-value pairs, sorted by time."""
    if not points:
        raise ValueError("keyframes requires at least one point")
    ordered = sorted(points, key=lambda item: _milliseconds(item[0]))
    normalized = [(at_ms(t.resolve()) if t.offsets else t, value) for t, value in ordered]
    segments = tuple(
        Tween(start, end, left, right, ease) for (start, left), (end, right) in pairwise(normalized)
    )
    return Curve(ordered[0][1], segments)


def evaluate(curve: Curve, at: Instant) -> PropertyValue:
    """Return the authored value at one instant."""
    if not isinstance(curve, Curve):
        raise TypeError("evaluate requires a Curve")
    moment = _milliseconds(at)
    value = curve.default
    for segment in curve.segments:
        if isinstance(segment, Step):
            if moment >= _milliseconds(segment.at):
                value = segment.value
            continue
        begin, finish = _milliseconds(segment.start), _milliseconds(segment.end)
        if moment < begin:
            break
        if moment >= finish:
            value = segment.to_value
            continue
        progress = (moment - begin) / (finish - begin) if finish != begin else Fraction(1)
        first, second = segment.ease.weights(progress)
        return _blend(segment.from_value, segment.to_value, first, second)
    return value
