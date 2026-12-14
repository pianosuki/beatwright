"""The river banks close into four double meridians at the collector."""

from __future__ import annotations

from collections.abc import Iterator
from math import cos, pi, sin, tau
from typing import Self

from geomotif.spatial import Point3

from beatwright.author.paths import WorldStroke

from . import riverbed, wake
from .space import add, ease, mix, yaw
from .space import roll as _rotate
from .space import scale as _scale

CLOSURE = 80050
BANKS = (5, 8, 12, 16)
RESERVED = frozenset(i + rim for i in BANKS for rim in (0, 1))
DARK = 0.002


class Meridian:
    """Two axes span one of the collector's tilted rings."""

    def __init__(self: Self, k: float, t: float) -> None:
        s = (t - wake.ARRIVAL) * 0.001
        radius = 3.18 + 1.4 * k + 0.06 * sin(s * 0.8)
        angle = 0.12 * s + k * 0.6
        self.a = _rotate(
            yaw(
                (radius, 0.0, 0.0),
                0.78 * sin(0.32 * s + 1.46 * k) * (1 - ease(97000, 106400, t)),
            ),
            angle,
        )
        self.b = _rotate((0.0, radius, 0.0), angle)

    def at(self: Self, theta: float) -> Point3:
        """Sample a point on the ring at an angle in radians."""
        return add(_scale(self.a, cos(theta)), self.b, sin(theta))

    def arc(self: Self, side: int, u: float) -> Point3:
        """Follow either bank from the bottom to the top of the ring."""
        return self.at(-pi * 0.5 + side * pi * u)


class Banks:
    """Keep the near ends feeding the arcs while the distant water rises."""

    def __init__(self: Self, t: float) -> None:
        self.t = t
        self.seconds, _, self.z = wake.current(t)
        self.curl = ease(wake.OUTLET, CLOSURE, t)
        self.light = ease(wake.OUTLET, 79350, t)
        forward = yaw(wake.river(t).forward, -wake.TURN)
        self.tail = add((0.0, -2.5, 0.0), forward, -4.5)

    def roll(self: Self, rail: int, u: float, target: Point3) -> Point3:
        """Lift one sample of a water rail toward its place on the ring."""
        at = self.z + 52.5 * u
        start = wake.local(riverbed._strand(rail, at, self.seconds), self.t)
        return self.lift(start, u, target)

    def lift(self: Self, start: Point3, u: float, target: Point3) -> Point3:
        """Raise the far end first and keep the near end in the current."""
        c = self.curl
        blend = c * c + (c * (2 - c) - c * c) * ease(0, 1, u)
        return add(mix(start, target, blend), self.tail, sin(pi * blend) * (1 - u))

    def water(self: Self) -> Iterator[WorldStroke]:
        """Let the inner rails disappear as the others form rings."""
        gain = ease(79750, 77750, self.t)
        if gain < DARK:
            return
        for rail in range(-17, 18):
            if abs(rail) in RESERVED:
                continue
            k = min(1.0, max(0.0, (abs(rail) - 5) / 11)) * 3
            ring = Meridian(k, self.t)
            cross = ease(-5, 5, rail)
            points = []
            values = []
            for j in range(106):
                u = j / 105
                target = mix(ring.arc(-1, u), ring.arc(1, u), cross)
                points.append(self.roll(rail, u, target))
                if j < 105:
                    values.append(gain * riverbed._light(rail, j, self.z, self.seconds))
            yield WorldStroke(
                _name(rail), tuple(points), riverbed._width(rail), opacity=tuple(values)
            )

    def bank(self: Self, ring: Meridian, rail: int, rim: int) -> WorldStroke:
        # Collapse 105 river intervals into 72 per half circle. At the
        # join only the repeated vertices disappear.
        """Join one bank to half a meridian, collapsing repeated vertices as it closes."""
        step = self.curl
        width = riverbed._width(rail)
        end_width = 1.35 if rim else 2.3
        end_light = 0.38 if rim else 0.83
        points = []
        values = []
        for j in range(106):
            u = j / 105
            u += (j * 72 // 105 / 72 - u) * step
            arc = ring.arc(-1 if rail < 0 else 1, u)
            points.append(self.roll(rail, u, _scale(arc, 1 + 0.032 * rim)))
            if j < 105:
                light = riverbed._light(rail, 105 * u, self.z, self.seconds)
                values.append(light + (end_light - light) * self.light)
        return WorldStroke(
            _name(rail),
            tuple(points),
            width + (end_width - width) * step,
            opacity=tuple(values),
        )

    @staticmethod
    def rings(ring: Meridian, k: int) -> Iterator[WorldStroke]:
        """Draw both rims as complete loops after the banks meet."""
        for rim in (0, 1):
            points = tuple(_scale(ring.at(tau * j / 144), 1 + 0.032 * rim) for j in range(145))
            yield WorldStroke(
                f"ring/{k}/{rim}",
                points,
                1.35 if rim else 2.3,
                opacity=0.38 if rim else 0.83,
            )

    def ticks(self: Self, ring: Meridian, k: int) -> Iterator[WorldStroke]:
        """Carry sixty radial marks from the banks onto each ring."""
        for j in range(60):
            radial = ring.at(tau * j / 60)
            factor = 0.026 if j % 5 else 0.09
            if self.curl < 1:
                angle = (j + 45) % 60 - 30
                side = -1 if angle < 0 else 1
                u = abs(angle) / 30
                start = self.roll(side * BANKS[k], u, ring.arc(side, u))
            else:
                start = radial
            end = add(start, radial, factor)
            yield WorldStroke(
                f"tick/{k}/{j}",
                (start, end),
                1.8,
                opacity=0.63 * ease(77950, CLOSURE, self.t),
            )


def _name(rail: int) -> str:
    return f"rail_m{-rail}" if rail < 0 else f"rail_{rail}"


def rosette(s: float, show: float, j: int, u: float) -> Point3:
    """Trace one of five lobed paths winding behind the jewel."""
    phase = tau * j / 5
    angle = tau * u
    radius = 2.45 * cos(s * 0.12)
    spin = -4 * angle + phase
    point = (
        4.95 * cos(angle) + radius * cos(spin),
        4.95 * sin(angle) + radius * sin(spin),
        2.5 * sin(3 * angle + 0.21 * s + phase) * (show * 1.15),
    )
    return _rotate(point, 0.12 * s)


def _rosettes(t: float) -> Iterator[WorldStroke]:
    s = (t - wake.ARRIVAL) * 0.001
    show = ease(wake.ARRIVAL, 104580, t)
    gain = ease(78650, CLOSURE, t) * (1 - 0.72 * ease(97000, 106400, t))
    for j in range(5):
        points = tuple(rosette(s, show, j, step / 256) for step in range(257))
        yield WorldStroke(f"rosette/{j}", tuple(points), 1.8, opacity=gain * (0.22 + 0.68 * show))
