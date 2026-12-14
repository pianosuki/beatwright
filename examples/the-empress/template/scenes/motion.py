"""Approximate sampled motion with piecewise-linear authoring curves.

Keep both endpoints. Split each fitted segment at the sample with the greatest
error until all sampled deviations fit within the tolerance.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from fractions import Fraction
from itertools import pairwise
from typing import cast

from beatwright.author import Curve, Ease, Instant, Step, Tween, at_ms, curve, rad, step, tween

type Point = tuple[float, float]


def evaluate_position(curve_value: Curve, time: int) -> tuple[float, float]:
    """Sample an authored two-axis position curve at an integer millisecond."""
    position = Fraction(time)
    selected = None
    for segment in curve_value.segments:
        at = segment.start if isinstance(segment, Tween) else segment.at
        if cast("Instant", at).resolve() <= position:
            selected = segment
        else:
            break
    if selected is None:
        return cast("tuple[float, float]", curve_value.default)
    if isinstance(selected, Step):
        return cast("tuple[float, float]", selected.value)
    start = cast("Instant", selected.start).resolve()
    end = cast("Instant", selected.end).resolve()
    if position >= end:
        return cast("tuple[float, float]", selected.to_value)
    low, high = selected.ease.weights((position - start) / (end - start))
    first = cast("tuple[float, float]", selected.from_value)
    second = cast("tuple[float, float]", selected.to_value)
    return (first[0] * low + second[0] * high, first[1] * low + second[1] * high)


def piecewise(points: Sequence[Sequence[float]], time: float) -> float:
    """Interpolate between keyframes with cosine easing. Hold the end values outside the range."""
    if time <= points[0][0]:
        return float(points[0][1])
    for index in range(1, len(points)):
        start, value = points[index - 1][0], points[index - 1][1]
        end, next_value = points[index][0], points[index][1]
        if start <= time <= end:
            if end == start:
                return float(next_value)
            progress = 0.5 - 0.5 * math.cos(math.pi * (time - start) / (end - start))
            return float(value) + (float(next_value) - float(value)) * progress
    return float(points[-1][1])


def keyframe_curve(points: Sequence[tuple[int, float]]) -> Curve:
    """A cosine-eased scalar curve through reviewed keyframes."""
    return curve(
        points[0][1],
        tuple(
            tween(at_ms(start), at_ms(end), first, last, Ease.IN_OUT_SINE)
            for (start, first), (end, last) in pairwise(points)
        ),
    )


def sample_times(start: int, end: int, step_ms: int, anchors: Iterable[int] = ()) -> list[int]:
    """Linear sample instants including the endpoints and any interior anchors."""
    return sorted(
        {
            start,
            end,
            *range(start + step_ms, end, step_ms),
            *(anchor for anchor in anchors if start < anchor < end),
        }
    )


def _fitted(low: tuple[int, Point], high: tuple[int, Point], time: int) -> Point:
    span = high[0] - low[0]
    ratio = 0.0 if span == 0 else (time - low[0]) / span
    return (
        low[1][0] + (high[1][0] - low[1][0]) * ratio,
        low[1][1] + (high[1][1] - low[1][1]) * ratio,
    )


def simplify_times(
    times: list[int],
    value: Callable[[int], Point],
    tolerance: float,
    distance: Callable[[Point, Point], float] = math.dist,
) -> list[int]:
    """Keep both endpoints and split chords whose worst sampled error exceeds the tolerance."""
    points = [(time, value(time)) for time in times]
    keep = {0, len(points) - 1}
    stack = [(0, len(points) - 1)]
    while stack:
        low, high = stack.pop()
        worst, chosen = 0.0, None
        for index in range(low + 1, high):
            deviation = distance(
                points[index][1], _fitted(points[low], points[high], points[index][0])
            )
            if deviation > worst:
                worst, chosen = deviation, index
        if chosen is not None and worst > tolerance:
            keep.add(chosen)
            stack.extend([(low, chosen), (chosen, high)])
    return [times[index] for index in sorted(keep)]


def linear_curve(times: Iterable[int], value: Callable[[int], Point]) -> Curve:
    """A piecewise-linear position path through the sampled instants."""
    points = [(time, value(time)) for time in times]
    return curve(
        points[0][1],
        tuple(
            tween(at_ms(first), at_ms(last), first_value, last_value)
            for (first, first_value), (last, last_value) in pairwise(points)
        ),
    )


def simplified_curve(
    start: int,
    end: int,
    step_ms: int,
    anchors: Iterable[int],
    value: Callable[[int], Point],
    tolerance: float = 0.5,
) -> Curve:
    """Sample a path and fit linear segments within the screen-space tolerance."""
    times = sample_times(start, end, step_ms, anchors)
    samples = {time: value(time) for time in times}
    kept = simplify_times(times, samples.__getitem__, tolerance)
    return linear_curve(kept, samples.__getitem__)


def scalar_curve(
    times: Iterable[int],
    value: Callable[[int], float],
    tolerance: float = 0.0005,
) -> Curve:
    """A simplified piecewise-linear scalar track."""
    ordered = list(times)
    samples = {time: value(time) for time in ordered}
    kept = simplify_times(
        ordered,
        lambda time: (samples[time], 0.0),
        tolerance,
        distance=lambda first, second: abs(first[0] - second[0]),
    )
    values = [(time, samples[time]) for time in kept]
    return curve(
        values[0][1],
        tuple(
            tween(at_ms(first), at_ms(last), first_value, last_value)
            for (first, first_value), (last, last_value) in pairwise(values)
        ),
    )


def angle_curve(
    times: Iterable[int],
    value: Callable[[int], float],
    tolerance: float = 0.0005,
) -> Curve:
    """A simplified piecewise-linear rotation track, in radians."""
    ordered = list(times)
    samples = {time: value(time) for time in ordered}
    kept = simplify_times(
        ordered,
        lambda time: (samples[time], 0.0),
        tolerance,
        distance=lambda first, second: abs(first[0] - second[0]),
    )
    values = [(time, rad(samples[time])) for time in kept]
    return curve(
        values[0][1],
        tuple(
            tween(at_ms(first), at_ms(last), first_value, last_value)
            for (first, first_value), (last, last_value) in pairwise(values)
        ),
    )


def vec2_curve(
    times: Iterable[int],
    value: Callable[[int], Point],
    tolerance: float = 0.001,
) -> Curve:
    """A simplified two-component track such as a non-uniform scale."""
    ordered = list(times)
    samples = {time: value(time) for time in ordered}
    kept = simplify_times(ordered, samples.__getitem__, tolerance)
    values = [(time, samples[time]) for time in kept]
    return curve(
        values[0][1],
        tuple(
            tween(at_ms(first), at_ms(last), first_value, last_value)
            for (first, first_value), (last, last_value) in pairwise(values)
        ),
    )


def simplified_vec2(
    start: int,
    end: int,
    step_ms: int,
    anchors: Iterable[int],
    value: Callable[[int], Point],
    tolerance: float = 0.001,
) -> Curve:
    """Sample a two-component track and fit linear segments within the tolerance."""
    return vec2_curve(sample_times(start, end, step_ms, anchors), value, tolerance)


def uniform_curve(scalar: Curve) -> Curve:
    """Lift a scalar curve into the uniform two-axis scale the transform needs."""
    return curve(
        cast("tuple[float, float]", (scalar.default, scalar.default)),
        tuple(
            tween(
                segment.start,
                segment.end,
                cast("tuple[float, float]", (segment.from_value, segment.from_value)),
                cast("tuple[float, float]", (segment.to_value, segment.to_value)),
                segment.ease,
            )
            if isinstance(segment, Tween)
            else step(segment.at, cast("tuple[float, float]", (segment.value, segment.value)))
            for segment in scalar.segments
        ),
    )


__all__ = [
    "Curve",
    "Step",
    "Tween",
    "angle_curve",
    "evaluate_position",
    "keyframe_curve",
    "linear_curve",
    "piecewise",
    "sample_times",
    "scalar_curve",
    "simplified_curve",
    "simplified_vec2",
    "simplify_times",
    "uniform_curve",
    "vec2_curve",
]
