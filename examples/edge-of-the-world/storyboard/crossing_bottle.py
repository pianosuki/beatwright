"""Follow the guide through the Klein bottle as it opens into the rim."""

from __future__ import annotations

from bisect import bisect_left
from functools import cache, lru_cache
from itertools import pairwise
from math import cos, exp, pi, sin, sqrt, tau
from typing import TYPE_CHECKING

from film.reversal import journey, orbit
from film.second import PEAK
from film.space import add, dot, ease, film_pose, mix, scale
from geomotif.surfaces import KleinBottle

from .crossing_camera import drive
from .project import Plot

if TYPE_CHECKING:
    from geomotif.spatial import CameraPose, Point3

    from .project import Emit

_SCENE = 12
_SLICES = 58
_RAILS = 12
_LOOPS = 20
_ORIGINAL = KleinBottle()


def _guide(u: float) -> Point3:
    return _ORIGINAL.offset_point(u, radial=2.23)


type Section = tuple[float, Point3, tuple[Point3, ...], tuple[Point3, ...]]


@lru_cache(maxsize=2)
def _sections(flat: float) -> tuple[Section, ...]:
    """Reuse the static weave while the camera moves through the intact bottle."""
    skin = KleinBottle(flatten=flat)
    rails = tuple(tau * (k + 0.5) / _RAILS for k in range(_RAILS))
    loops = tuple(tau * k / _LOOPS for k in range(_LOOPS + 1))
    return tuple(
        (
            a,
            skin.offset_point(a),
            tuple(skin.point(a, v) for v in rails),
            tuple(skin.point(a, v) for v in loops),
        )
        for a in (tau * j / _SLICES for j in range(_SLICES + 1))
    )


def _weave(p: Plot, s: float, flat: float, outside: float) -> None:
    for j, ((a, center, rails, loop), (_, _, next_rails, _)) in enumerate(
        pairwise(_sections(flat))
    ):
        delta = add(center, p.cam.eye, -1)
        near = ease(21, 4, sqrt(dot(delta, delta)))
        wave = (0.5 + 0.5 * cos(a * 5 - s * 3.35)) ** 9
        strength = 0.15 + 0.7 * near + 0.38 * outside
        ink = strength * (0.65 + 0.35 * wave)
        for k, (start, end) in enumerate(zip(rails, next_rails, strict=True)):
            p.line(1000 + j * 20 + k, start, end, 2.15, ink * (1 - 0.92 * flat))
        if j % 2 == 0 or near > 0.2:
            for k, (start, end) in enumerate(pairwise(loop)):
                p.line(
                    4000 + j * 40 + k,
                    start,
                    end,
                    1.65,
                    (1 - flat) * strength * (0.38 if j % 2 else 0.94),
                )
        if j % 4 == 0:
            p.star(7000 + j, center, 2.3 + wave, 0.81)


@cache
def _phrase(start: int) -> tuple[int, ...]:
    attacks = PEAK.attacks
    first = bisect_left(attacks, start)
    answer = bisect_left(attacks, start + 1875)
    return attacks[first : first + 5] + attacks[answer : answer + 3]


def _motif(
    p: Plot,
    t: int,
    start: int,
    center: Point3,
    right: Point3,
    up: Point3,
    phase: float,
    ink: float,
    width: float,
) -> None:
    notes = _phrase(start)
    if t < notes[0] or t > notes[7] + 675:
        return
    for offset, count, jump, root, tail in ((0, 5, -2, phase, 492), (5, 3, -1, phase - pi, 670)):
        last = notes[offset + count - 1]
        life = ease(last + tail, last + 265, t) * ink
        points = []
        for j in range(count):
            angle = root - tau * j * jump / count
            points.append(add(add(center, right, cos(angle)), up, sin(angle)))
        for j, point in enumerate(points):
            age = t - notes[offset + j]
            if age < 0:
                break
            tip = mix(point, points[(j + 1) % count], ease(0, 234.375, age))
            # Native capture reserves a line and two stars on every attack,
            # even if their geometry or opacity falls below Plot's thresholds.
            index = offset + j
            p.line(20000 + index, point, tip, width, life * (0.66 + 0.34 * exp(-age / 430)))
            p.star(22000 + 2 * index, point, width * 0.82, life * 0.9)
            p.star(22001 + 2 * index, tip, width * 1.04, life * exp(-age / 254))


@cache
def _throat() -> tuple[CameraPose, Point3]:
    basis = film_pose(journey(209000))
    along = add(basis.eye, basis.forward, 12)
    center = add(add(along, basis.right, 6.25), basis.vertical, 0.9)
    return basis, center


def draw(emit: Emit, t: int) -> None:
    """Emit the bottle weave and its three musical replies during scene 12."""
    if not 194280 <= t < 218500:
        return
    alpha = ease(194280, 195127, t) * ease(218500, 217800, t)
    if alpha == 0:
        return
    p = Plot(emit, _SCENE, drive(film_pose(journey(t)), t), alpha)
    flat = ease(214775, 218448, t)
    s = (t - 202627) * 0.001
    u = orbit(t)
    outside = ease(211350, 215600, t) + ease(204640, 200630, t)
    _weave(p, s, flat, outside)
    p.star(7100, _guide(u + 0.49), 1.85 + PEAK.pulse(t) * 0.83, 1 - outside)
    for j in range(1, 9):
        p.dot(7100 + j, _guide(u + 0.49 - 0.014 * j), 1.03, (1 - j / 9) * (1 - outside))
    p.star(7200, (0, 0, 0), 6.3, ease(201132, 197000, t))
    if 198877 <= t < 202627:
        _motif(p, t, 198877, (9, 9, -9), (5, 0, -1.5), (0, 5, 0), pi / 2, 0.57, 5.1)
    if 206377 <= t < 210000:
        basis, center = _throat()
        _motif(
            p,
            t,
            206377,
            center,
            scale(basis.right, 1.7),
            scale(basis.vertical, 1.7),
            pi / 2,
            0.55,
            2.65,
        )
    if t >= 213877:
        _motif(p, t, 213877, (-8, 5, -9), (5, 0, 1.1), (0, 4.7, 0), 0.77, 0.56, 5.5)
