"""Extract a relative figure from a run of active osu!standard objects."""

from __future__ import annotations

from dataclasses import dataclass
from math import atan2, hypot, isfinite, pi, tau
from typing import TYPE_CHECKING, Self

if TYPE_CHECKING:
    from collections.abc import Sequence

    from beatwright.imports.rhythm import HitObject, Point


@dataclass(frozen=True, slots=True)
class SpokeFigure:
    """A sequence of radial positions starting at spoke zero.

    Positive steps advance clockwise in the map's downward y axis. Each reach
    is a fraction of the largest radius. The caller chooses where to place the figure.
    """

    times: tuple[int, ...]
    sides: int
    step: int
    reach: tuple[float, ...]

    @property
    def order(self: Self) -> tuple[int, ...]:
        """Return the visited spoke of each attack, including later laps."""
        return tuple(i * self.step % self.sides for i in range(len(self.times)))


def spoke_figure(
    heads: Sequence[HitObject],
    *,
    sides: int,
    center: Point = (256.0, 192.0),
    tolerance: float = 0.055,
) -> SpokeFigure:
    """Measure a regular polygon or star in song order.

    Select the phrase with `Rhythm.active`. Each turn must stay within
    `tolerance` of the same integer step, in fractions of one spoke.
    The shortest turn sets the sign. A half turn is ambiguous and raises
    ValueError. The sequence can span several turns or end partway through one.
    """
    if type(sides) is not int or sides < 3:
        raise ValueError("A spoke figure needs at least three sides")
    if not 0 <= tolerance < 0.5:
        raise ValueError("Turn tolerance must be in [0, 0.5)")
    if len(heads) < sides:
        raise ValueError("Select at least as many heads as sides")
    radii = []
    times: list[int] = []
    previous = 0.0
    step = 0
    for hit in heads:
        if hit.kind == "spinner" or (times and hit.time <= times[-1]):
            raise ValueError(f"Expected distinct active heads in song order at {hit.time} ms")
        x, y = hit.points[0]
        dx, dy = x - center[0], y - center[1]
        radius = hypot(dx, dy)
        if not isfinite(radius) or not radius:
            raise ValueError(f"Expected a finite nonzero radius at {hit.time} ms")
        angle = atan2(dy, dx)
        if times:
            turn = ((angle - previous + pi) % tau - pi) * sides / tau
            if not step:
                step = round(turn)
            if not step or abs(step) * 2 == sides or abs(step - turn) > tolerance:
                raise ValueError(f"Cannot follow a consistent spoke order at {hit.time} ms")
        times.append(hit.time)
        radii.append(radius)
        previous = angle
    outer = max(radii)
    return SpokeFigure(tuple(times), sides, step, tuple(radius / outer for radius in radii))
