"""Project the disk's rim, pentagonal blocks and reversing falls."""

from __future__ import annotations

from functools import cache
from math import cos, fmod, pi, sin, sqrt, tau
from typing import TYPE_CHECKING

from film.brush import noise
from film.ground import _patch
from film.space import add, dot, ease, mix, scale, xz

if TYPE_CHECKING:
    from film.space import Point3

    from .project import Plot

ORIGIN: Point3 = (0.0, 0.0, 0.0)
RADIUS = 20.0


def norm(point: Point3) -> float:
    """Measure a film vector with the same dot product used for projection."""
    return sqrt(dot(point, point))


def _radial(point: Point3) -> Point3:
    return scale(point, 1 / max(1e-12, norm(point)))


def _film_corner(point: Point3) -> Point3:
    # The film's tiling rounds this shared vertex up at the ninth decimal.
    if point == (0.510179197, 0.0, -0.842767324):
        return 0.510179198, 0.0, -0.842767324
    return point


@cache
def _lattice() -> tuple[tuple[int, float, tuple[Point3, ...], tuple[Point3, ...]], ...]:
    edges, _ = _patch()
    vertices = (tuple(map(_film_corner, edge)) for edge in edges)
    return tuple(
        (index, norm(edge[1]), edge, tuple(map(_radial, edge)))
        for index, edge in enumerate(vertices, 1)
    )


@cache
def _blocks() -> tuple[tuple[float, Point3, tuple[Point3, ...]], ...]:
    _, tiles = _patch()
    return tuple(
        (
            norm(center),
            scale(center, RADIUS),
            tuple(scale(_film_corner(p), RADIUS) for p in corners),
        )
        for center, *corners in tiles
    )


def _bend(a: Point3, b: Point3, bend: Point3, u: float) -> Point3:
    return add(mix(a, b, u), bend, 4 * u * (1 - u))


def _ground(
    p: Plot,
    t: int,
    radius: float,
    s: float,
    rise: float,
    outside: float,
    signal: float,
    *,
    outer: bool,
) -> None:
    cutoff = 0.966 if outer else 0.978
    for index, distance, edge, radial in _lattice():
        if distance > cutoff:
            continue
        gain = ease(215752 + 1720 * (1 - distance), 217900 + 1620 * (1 - distance), t)
        spike = 0.5 + 0.5 * cos(16 * distance - 3 * (s + 15))
        power = (
            gain
            * (0.58 + 0.23 * spike + 0.17 * signal * spike**8)
            * (1 - 0.56 * rise + 0.37 * outside)
        )
        if power * p.alpha < 0.016:
            continue
        a, m, b = (
            mix(scale(v, radius), scale(w, radius), gain) for v, w in zip(radial, edge, strict=True)
        )
        bend = add(m, scale(add(a, b), 0.5), -1)
        steps = (3 if outer else 4) if distance < 0.78 else 2 if distance < 0.91 else 1
        width = 5 + 2.6 * (1 - distance)
        start = _bend(a, b, bend, 0)
        for k in range(steps):
            end = _bend(a, b, bend, (k + 1) / steps)
            p.line(1000000 + 6 * index + k, start, end, width, power)
            start = end


def _insets(p: Plot, light: float, s: float) -> None:
    for i, (radius, center, corners) in enumerate(_blocks()):
        if radius > 0.882:
            continue
        base = 1100000 + i * 20
        wave = (0.5 + 0.5 * cos(16 * radius - 3 * (s + 15))) ** 5
        points = tuple(mix(center, point, 0.46 + 0.16 * wave) for point in corners)
        for j, point in enumerate(points):
            p.line(base + j, point, points[(j + 1) % 5], 3.4, light * (0.4 + 0.46 * wave))
            if radius < 0.72:
                p.line(base + 5 + j, point, corners[j], 2.8, 0.44 * light)
        if i % 5 == 0:
            p.star(base + 10, center, 5 + wave * 6, light)


def _terraces(p: Plot, climb: float) -> None:
    for i, (radius, center, corners) in enumerate(_blocks()):
        if radius > 0.86:
            continue
        base = 5000 + i * 10
        height = (1 - radius) ** 0.51 * (0.9 + noise(13 * (i + 1)) * 12) * climb
        lift = (0.0, height, 0.0)
        foot = tuple(mix(center, v, 0.53) for v in corners)
        top = tuple(add(v, lift) for v in foot)
        for k in range(5):
            p.line(base + k, top[k], top[(k + 1) % 5], 3.35, climb * 0.73)
            if k % 2 == 0:
                p.line(base + 5 + k, foot[k], top[k], 3.0, climb * 0.56)


@cache
def _streams() -> tuple[tuple[float, Point3, float, float], ...]:
    return tuple(
        (angle, xz(20.035, angle), noise(11 * k + 7), 0.16 + 0.14 * noise(53 * k))
        for k, angle in enumerate(tau * noise(91 * k + 6) for k in range(210))
    )


def _stream_point(
    edge: Point3, angle: float, spread: float, outside: float, length: float, u: float
) -> Point3:
    return add(
        add(edge, xz(u * u * spread, angle, length * u)),
        xz(outside * 6 * sin(u * pi / 1.8), angle + pi / 2),
    )


def _falls(p: Plot, s: float, outside: float, appear: float, beat: float) -> None:
    spread = 0.13 + outside * 6
    for k, (angle, edge, q, speed) in enumerate(_streams()):
        length = (3 + 27 * q * q) * (2 * outside - 1)
        age = fmod(10 + s * speed + 4 * q, 1.0)
        head = _stream_point(edge, angle, spread, outside, length, age)
        tail = _stream_point(edge, angle, spread, outside, length, age * 0.85)
        shade = (0.22 + 0.77 * q) * appear
        light = shade * (1 - age)
        p.line(10000 + k, tail, head, 3.8, light)
        if k % 3 == 0:
            a = _stream_point(edge, angle, spread, outside, length, 0)
            for n in range(4):
                b = _stream_point(edge, angle, spread, outside, length, (n + 1) / 4)
                p.line(10500 + 4 * k + n, a, b, 3.6, 0.42 * shade)
                a = b
        p.dot(15000 + k, head, 3.3 + beat, light)
        if k % 30 == 0:
            p.star(16000 + k, edge, 2.8 + beat, shade)


def disk(
    p: Plot, t: int, rise: float, outside: float, signal: float, beat: float, *, outer: bool
) -> None:
    """Paint the continuous conic when possible and clipped arcs near its horizon."""
    s = (t - 232627) * 0.001
    appear = ease(215752, 219200, t)
    radius = 9.5 + (RADIUS - 9.5) * ease(214775, 218448, t)
    x, z = (radius, 0.0, 0.0), (0.0, 0.0, radius)
    p.ring(0, ORIGIN, x, z, appear)
    p.ring(1, ORIGIN, scale(x, 0.986), scale(z, 0.986), 0.64 * appear)

    close = ease(219200, 222100, t) * ease(226900, 224750, t) + ease(229000, 231000, t) * ease(
        254850, 252800, t
    )
    if close > 0:
        for i in range(200):
            for layer in range(3):
                r, y = radius + layer * 0.044, -layer * 0.06
                p.line(
                    1200000 + 3 * i + layer,
                    xz(r, tau * i / 200, y),
                    xz(r, tau * (i + 1) / 200, y),
                    4.0 if layer == 0 else 1.85,
                    close * (0.96 if layer == 0 else 0.62),
                )
    _ground(p, t, radius, s, rise, outside, signal, outer=outer)
    if t > 219127:
        light = ease(219127, 224127, t) * (1 - 0.68 * rise + 0.32 * outside)
        _insets(p, light, s)
    if t < 225000:
        climb = ease(217627, 220330, t) * ease(224900, 220900, t)
        _terraces(p, climb)
    _falls(p, s, outside, appear, beat)
