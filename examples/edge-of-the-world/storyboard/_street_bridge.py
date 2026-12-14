"""Draw the bridge deck, suspension and estuary as sprites."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import replace
from math import exp, sin
from typing import TYPE_CHECKING

from film.bridge import _height
from film.brush import noise
from film.cityview import DECK_Y, SEA_Y, fog, in_view
from film.first import FIRST
from film.space import add, dot, ease, mix, scale

from .project import screen, view

if TYPE_CHECKING:
    from collections.abc import Callable

    from film.space import Point3

    from ._street_features import StreetPlot
    from .project import Plot

type _Pulse = tuple[float, float, float, float]


def _pulses(t: float) -> list[_Pulse]:
    if t > 127500:
        return []
    hits = FIRST.charges
    pulses = []
    for note in reversed(hits[: bisect_right(hits, t)]):
        age = t - note
        if age > 1700:
            break
        offset = note - 108877
        downbeat = offset % 1875 == 0
        front = max(-19.0, offset * 0.016 + 3) + age * (0.088 if downbeat else 0.046)
        pulses.append(
            (front, 2.6 + age * 0.003, exp(-age / (1300 if downbeat else 670)), ease(0, 54, age))
        )
    return pulses


def _cable(z: float, u: float, side: int) -> Point3:
    sag = 2 * u - 1
    return side * 5.72, DECK_Y + 1.9 + 15.6 * sag * sag, z


def _water(p: StreetPlot, seconds: float, tide: float) -> None:
    for j in range(320):
        z = -15 + 246 * noise(109 * j + 7)
        x = (-1 if j % 2 else 1) * (4 + 105 * noise(67 * j + 13))
        at = (x + 0.6 * sin(seconds + j), SEA_Y, z)
        depth = p.depth(at)
        if depth > 2 and in_view(p.cam, at, 10):
            shimmer = 0.62 + 0.38 * sin(1.72 * seconds - 0.19 * z + j)
            p.stamp(
                100 + j,
                "swake",
                at,
                (2.4 + 7 * noise(23 * j + 4), 0, 0),
                (0, 0, 0.8 + 1.1 * noise(73 * j)),
                (0.07 + 0.32 * tide) * fog(depth, 170) * shimmer,
            )


def _deck_panel(
    plot: Plot, feature: int, a: Point3, b: Point3, c: Point3, d: Point3, ink: float
) -> None:
    if ink * plot.alpha < 0.016:
        return
    cam = plot.cam
    normal = (0.0, c[2] - a[2], a[1] - c[1])
    reach = (
        abs(dot(normal, cam.forward))
        + (900 * abs(dot(normal, cam.right)) + 600 * abs(dot(normal, cam.vertical))) / cam.focal
    )
    # Clip at the first depth that a ray in the padded gate can reach.
    near = max(0.16, abs(dot(normal, add(a, cam.eye, -1))) / reach)
    corners = tuple(view(cam, point) for point in (a, b, c, d))
    clipped = []
    prev = corners[-1]
    for point in corners:
        if prev[2] < near < point[2] or point[2] < near < prev[2]:
            clipped.append(screen(cam, mix(prev, point, (near - prev[2]) / (point[2] - prev[2]))))
        if point[2] >= near:
            clipped.append(screen(cam, point))
        prev = point
    for j in range(2, len(clipped)):
        plot.triangle(feature + 2 * (j - 2), clipped[0], clipped[j - 1], clipped[j], ink)


def _rails(p: StreetPlot, j: int, z: float, y: float, mist: float) -> None:
    if not ((j % 8 == 0 and j < 48) or j in (48, 51, 54)):
        return
    end = min(210, z + 40) if j < 48 else min(250, z + 15)
    end_y = _height(end)
    for bank, x in enumerate((-5.0, 5.0)):
        for rail in range(2):
            rise = rail * 0.79
            p.stroke(
                1001 + 10 * j + 2 * bank + rail,
                (x, y + rise, z),
                (x, end_y + rise, end),
                1.62 if rail else 2.5,
                (0.65 if rail else 0.94) * mist,
            )


def _deck(p: StreetPlot, t: float) -> None:
    row_margin = 5 * abs(p.cam.forward[0]) + 0.85 * abs(p.cam.forward[1])
    pulses = _pulses(t)
    for j in range(56):
        z = -30 + 5 * j
        z1 = z + 5
        y, y1 = _height(z), _height(z1)
        depth = p.depth((0, y, z))
        if max(depth, p.depth((0, y1, z1))) + row_margin <= 0.16:
            _rails(p, j, z, y, 1)
            continue
        mist = fog(depth, 192)
        feature = 1000 + 10 * j
        charge = max(
            (exp(-abs(z - front) / radius) * decay * rise for front, radius, decay, rise in pulses),
            default=0.0,
        )
        p.stroke(feature, (-4.72, y, z), (4.72, y, z), 2.70, (0.49 + 0.62 * charge) * mist)
        if depth < 154:
            _deck_panel(
                p.world,
                900000 + j * 10,
                (-5, y, z),
                (5, y, z),
                (5, y1, z1),
                (-5, y1, z1),
                mist * (0.061 + 0.144 * charge),
            )
            if j % 2 == 0:
                for bank, x in enumerate((-5.0, 5.0)):
                    p.stroke(feature + 7 + bank, (x, y, z), (x, y + 0.79, z), 2.3, 0.65 * mist)
        _rails(p, j, z, y, mist)
        if j % 2 == 0:
            for bank, x in enumerate((-5.0, 5.0)):
                p.stroke(feature + 5 + bank, (x, y - 0.85, z), (x, y1, z1), 1.6, 0.49 * mist)


def _piers(p: StreetPlot, tide: float, reflect: Callable[[Point3], Point3]) -> None:
    for k in range(5):
        z = -43 + 66 * k
        depth = p.depth((0, 0, z))
        if depth < -5:
            continue
        mist = fog(depth, 210)
        feature = 2000 + 60 * k
        for bank, side in enumerate((-1, 1)):
            peak = _cable(z, 0, side)
            knee, foot = (side * 7.25, 11.9, z), (side * 7.25, SEA_Y, z)
            pier = feature + 16 * bank
            low = (peak[0], DECK_Y - 6, z)
            back = (0, 0, 2.15)
            knee_back, foot_back = add(knee, back), add(foot, back)
            p.stroke(pier, foot, knee, 2.6, 0.99 * mist)
            p.stroke(pier + 1, knee, peak, 2.6, 0.93 * mist)
            p.stroke(pier + 2, peak, low, 2.45, 0.87 * mist)
            p.stroke(pier + 3, foot_back, knee_back, 1.9, 0.63 * mist)
            p.stroke(pier + 4, foot, reflect(mix(foot, knee, 0.39)), 2.0, 0.43 * tide * mist)
            p.world.quad(910000 + pier * 10, foot, knee, peak, low, 0.24 * mist)
            p.world.quad(910006 + pier * 10, foot, knee, knee_back, foot_back, 0.16 * mist)
            p.stroke(pier + 5, knee_back, add(peak, back), 1.7, 0.62 * mist)
            p.stroke(pier + 6, (side * 5.0, DECK_Y, z), (knee[0], DECK_Y, z), 2.1, 0.74 * mist)
            p.stroke(
                pier + 7, reflect(mix(foot, knee, 0.54)), reflect(knee), 1.55, 0.27 * tide * mist
            )
        a, b, c, d = (-7.25, 9.7, z), (-4.8, 13.1, z), (4.8, 13.1, z), (7.25, 9.7, z)
        p.stroke(feature + 33, a, b, 2.45, 0.85 * mist)
        p.stroke(feature + 34, b, c, 2.6, 0.9 * mist)
        p.stroke(feature + 35, c, d, 2.45, 0.85 * mist)
        p.stroke(feature + 36, (-6.2, 11.1, z + 2.15), (6.2, 11.1, z + 2.15), 1.75, 0.56 * mist)


def _suspension(p: StreetPlot) -> None:
    for span in range(4):
        z = -43 + 66 * span
        for bank, side in enumerate((-1, 1)):
            for k in range(12):
                u, v = k / 12, (k + 1) / 12
                a, b = _cable(z + 66 * u, u, side), _cable(z + 66 * v, v, side)
                mist = fog(p.depth(scale(add(a, b), 0.5)), 185)
                feature = 3000 + span * 100 + bank * 40 + k * 3
                p.stroke(feature, a, b, 2.6, 0.89 * mist)
                if k > 0:
                    odd = k % 2
                    p.stroke(
                        feature + (-1 if odd else 1),
                        a,
                        (side * 5.0, _height(a[2]), a[2]),
                        1.5 if odd else 1.75,
                        (0.39 if odd else 0.63) * mist,
                    )


def bridge(p: StreetPlot, t: float) -> None:
    """Emit the near bridge panels and queue its linework and water marks."""
    alpha = p.world.alpha * ease(146900, 136000, t)
    if alpha < 0.004:
        return
    p = replace(p, world=replace(p.world, alpha=alpha))
    tide = ease(108877, 109650, t) * ease(125752, 122800, t)
    seconds = (t - 108877) * 0.001

    def reflect(at: Point3) -> Point3:
        x, y, z = at
        return (
            x + 0.18 * sin(0.43 * z - 2.6 * seconds),
            2 * SEA_Y - y + 0.25 * sin(0.19 * z + seconds),
            z,
        )

    _water(p, seconds, tide)
    _deck(p, t)
    _piers(p, tide, reflect)
    _suspension(p)
