"""Close the river into the collector's four hoops around the rotating jewel."""

from __future__ import annotations

from dataclasses import replace
from itertools import groupby
from math import cos, fmod, sin, tau
from operator import itemgetter
from typing import TYPE_CHECKING

from film import wake
from film.brush import noise
from film.outlet import BANKS, CLOSURE
from film.space import add, ease, mix, polar, roll, scale
from geomotif.polytopes import cell24

from ._current_pool import drift
from ._current_water import hoop_gain

if TYPE_CHECKING:
    from geomotif.spatial import Point3

    from ._current_water import Water
    from .project import Plot


_CENTER = (0.0, 0.0, 0.0)
_ORBIT_STARTS = (78190, 78330, 79550, 79780, CLOSURE)
_JEWEL = cell24()
_JEWEL_EDGES = {k: tuple(h for _, h in edges) for k, edges in groupby(_JEWEL.edges, itemgetter(0))}


def collector(plot: Plot, water: Water) -> None:
    """Draw the closing rings, rosettes, jewel and illuminated cage."""
    t = water.t
    seconds = (t - wake.ARRIVAL) * 0.001
    unveil = ease(wake.ARRIVAL, 104580, t)
    pull = ease(97000, 106400, t)
    plot = replace(plot, alpha=plot.alpha * ease(105127, 104310, t))

    _hoops(plot, water)
    _rosettes(plot, t, seconds, unveil, pull)
    _jewel(plot, 0.21 * seconds, ease(79550, 86000, t) * (1 - pull))

    cage = ease(CLOSURE, 81600, t)
    for j in range(27):
        angle = tau * j / 27 + 0.14 * seconds
        a = polar(8.3, angle)
        b = polar(8.3, angle + 0.43, 16)
        u = fmod(2 + noise(j * 82) * 2 + seconds * 0.22, 1)
        base = 18000 + 3 * j
        plot.line(base, a, b, 1.52, 0.52 * cage)
        plot.line(base + 1, b, polar(1, angle + 0.53, 21), 1.5, 0.42 * cage)
        plot.dot(base + 2, mix(b, a, u), 2.6, 0.81 * cage * ease(0, 0.07, u) * ease(1, 0.93, u))
    drift(plot, 18200, seconds + 10, 48, 0.83 * cage)
    plot.star(18300, _CENTER, 3 + 3 * pull, 0.92 * ease(78650, CLOSURE, t))


def _hoops(plot: Plot, water: Water) -> None:
    t = water.t
    hoop = hoop_gain(t)
    ticks = ease(77950, CLOSURE, t)
    finer = ease(78680, 79850, t)
    for k, ring in enumerate(water.hoops):
        base = 16000 + 128 * k
        plot.ring(base, _CENTER, ring.a, ring.b, 0.83 * hoop)
        plot.ring(base + 1, _CENTER, scale(ring.a, 1.032), scale(ring.b, 1.032), 0.38 * hoop)
        for j in range(60):
            major = j % 5 == 0
            gain = ticks * (1.0 if major else finer)
            if gain <= 0:
                continue
            radial = ring.at(tau * j / 60)
            angle = (j + 45) % 60 - 30
            side = -1 if angle < 0 else 1
            center = water.point(side * BANKS[k], abs(angle) / 30) if water.curl < 1 else radial
            plot.line(
                base + 2 + j,
                center,
                add(center, radial, 0.09 if major else 0.026),
                1.8,
                0.63 * gain,
            )
            if major:
                plot.dot(base + 64 + j // 5, center, 2.9, 0.85 * gain)


def _rosettes(plot: Plot, t: int, seconds: float, unveil: float, pull: float) -> None:
    radius = 2.45 * cos(seconds * 0.12)
    sweep = 0.12 * seconds

    def orbit(angle: float, phase: float) -> Point3:
        rise = 2.875 * unveil * sin(3 * angle + 0.21 * seconds + phase)
        return roll(add(polar(4.95, angle), polar(radius, -4 * angle + phase, rise)), sweep)

    for i, start in enumerate(_ORBIT_STARTS):
        base = 17000 + 96 * i
        show = ease(start, CLOSURE + 250 * i, t)
        if show <= 0:
            continue
        phase = tau * i / 5
        gain = show * (0.22 + 0.68 * unveil) * (1 - 0.72 * pull)
        a = orbit(0, phase)
        for j in range(1, 71):
            b = orbit(tau * j / 70, phase)
            plot.line(base + j, a, b, 1.8, gain)
            a = b
        u = fmod(0.05 * seconds + phase + 1, 1)
        plot.star(base, orbit(tau * u, phase), 4, show * unveil)


def _jewel(plot: Plot, phase: float, show: float) -> None:
    if show <= 0:
        return
    points = _JEWEL.project(
        xw=phase, yz=phase * 0.81, xy=phase * 0.7, distance=1.9 / 0.65, scale=2.32 / 0.65
    )
    for k, point in enumerate(points):
        plot.star(5000 + k, point, 2.6, 0.95 * show)
        for h in _JEWEL_EDGES.get(k, ()):
            z = 0.5 * (point[2] + points[h][2])
            plot.line(
                5100 + 24 * k + h,
                point,
                points[h],
                1.86,
                show * max(0.0, min(1.0, 0.64 - 0.16 * z)),
            )
