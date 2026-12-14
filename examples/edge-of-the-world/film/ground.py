"""Draw the tiling, parapets, rising lights and rim of the disk."""

from __future__ import annotations

from functools import cache
from math import atan2, cos, dist, fmod, sin, tau
from typing import TYPE_CHECKING

from geomotif.motifs import PoincarePentagons

from .brush import DARK, noise
from .space import add, ease, mix, scale, unit, xz, yaw

if TYPE_CHECKING:
    from geomotif import Point
    from geomotif.spatial import Point3

    from .brush import Pen

_RADIUS = 20.0
_ORIGIN = (0.0, 0.0, 0.0)


def _world(point: Point) -> Point3:
    # Match the precision of the coordinates in the film's generated header.
    x, z = point
    return round(x, 9), 0.0, round(z, 9)


@cache
def _patch() -> tuple[tuple[tuple[Point3, ...], ...], tuple[tuple[Point3, ...], ...]]:
    motif = PoincarePentagons(cutoff=0.984, subdivisions=2)
    edges = tuple(tuple(map(_world, path.points)) for path in motif.build().paths)
    tiles = tuple((_world(tile.center), *map(_world, tile.corners)) for tile in motif.tiles())
    return edges, tiles


@cache
def _rim() -> tuple[Point3, ...]:
    return tuple(xz(1.0, tau * j / 300) for j in range(301))


def surface(p: Pen, t: float, balance: float, outside: float, signal: float) -> None:
    """Queue the disk at song time in milliseconds with the caller's 165 ms pulse.

    Balance, outside and signal are fractions in [0, 1]. Off-schedule blends
    can exceed the path API's opacity limit, so cap those marks at one.
    """
    if t <= 215752:
        return

    d = (t - 217627) * 0.001
    radius = 9.5 + (_RADIUS - 9.5) * ease(214775, 218448, t)
    slope = (1 - balance) * 0.39

    @cache
    def pull(rad: float) -> float:
        return ease(215752 + 1720 * (1 - rad), 217900 + 1620 * (1 - rad), t)

    @cache
    def ground(v: Point3) -> Point3:
        rad = dist(v, _ORIGIN)
        u = pull(rad)
        start = scale(unit(v), radius) if rad else _ORIGIN
        level = slope * sin(12 * rad - 1.5 * d)
        return add(mix(start, scale(v, _RADIUS), u), (0.0, u * level, 0.0))

    edges, tiles = _patch()
    edge_light = 1 - 0.56 * balance + 0.37 * outside
    for i, (start, mid, end) in enumerate(edges):
        rad = dist(mid, _ORIGIN)
        spike = 0.5 + 0.5 * cos(16 * rad - 3 * d)
        shade = (0.58 + 0.23 * spike + 0.17 * signal * spike**8) * edge_light * pull(rad)
        if shade < DARK:
            continue
        a, b, m = ground(start), ground(end), ground(mid)
        bend = add(m, scale(add(a, b), 0.5), -1)
        steps = 8 if rad < 0.87 else 4 if rad < 0.96 else 2
        points = tuple(
            add(mix(a, b, u), bend, 4 * u * (1 - u)) for u in (j / steps for j in range(steps + 1))
        )
        p.path(f"ground/edge/{i}", points, 4.9 + 2.6 * (1 - rad), min(1.0, shade))

    lift = ease(217627, 220330, t) * (1 - ease(220900, 224900, t))
    light = ease(219127, 224127, t) * (1 - 0.68 * balance + 0.32 * outside)
    lamps = ease(219520, 220627, t) * (1 - 0.7 * balance + outside * 0.7)
    if lift or light or lamps:
        for i, (center, *corners) in enumerate(tiles, 1):
            c = ground(center)
            rad = dist(center, _ORIGIN)
            pitch = atan2(center[0], center[2])
            y = (
                (1 - rad) ** 0.51
                * (0.9 + noise(13 * i) * 12)
                * (0.77 + 0.22 * cos(d * 1.2 + 6 * pitch))
            )
            height = lift * y
            name = f"ground/tile/{i}"

            if rad < 0.95 and light >= DARK:
                wave = (0.5 + 0.5 * cos(16 * rad - 3 * d)) ** 5
                rim = tuple(map(ground, corners))
                inside = tuple(mix(c, v, 0.46 + 0.16 * wave) for v in rim)
                inset_light = min(1.0, light * (0.4 + 0.46 * wave))
                for j in range(5):
                    p.line(f"{name}/inset/{j}", inside[j], inside[(j + 1) % 5], 3.35, inset_light)
                    p.line(f"{name}/spoke/{j}", inside[j], rim[j], 2.8, 0.44 * light)
                if i % 5 == 1:
                    p.star(name + "/inset-light", c, 5 + 6 * wave, min(1.0, light))

            intensity = 0.35 + 0.42 * noise(98 * i)
            if height > 0.04 and balance < 1:
                tip = add(add(c, (0.0, height, 0.0)), xz(height * 0.42, pitch + 2.1 + d * 0.32))
                twist = 1.1 + 0.48 * sin(5 * pitch - 0.25 * d)
                offsets = tuple(scale(add(v, center, -1), _RADIUS) for v in corners)
                feet = tuple(add(c, v, 0.48) for v in offsets)
                tops = tuple(add(tip, yaw(v, twist), 0.48 - 0.27) for v in offsets)
                beam = intensity * (1 - balance)
                for j in range(5):
                    p.line(f"{name}/post/{j}", feet[j], tops[j], 1.6, beam * 0.72)
                    p.line(f"{name}/top/{j}", tops[j], tops[(j + 1) % 5], 2.6, beam)
                p.line(name + "/axis", c, tip, 1.9, 0.28 * (1 - balance))
                if i % 6 == 1:
                    p.star(name + "/tip-light", tip, 3 + 2 * signal, beam)

            if i % 3 == 0 and lamps >= DARK:
                life = fmod(2 + 0.15 * d + noise(15 * i), 1.0)
                rise = outside * life
                p.point(
                    name + "/rising-light",
                    add(c, (0.0, height + rise * 28, 0.0)),
                    2.8 + signal * 1.1,
                    min(1.0, intensity * lamps * (1 - rise)),
                    15,
                )

    rim_light = ease(215752, 218448, t)
    for k in range(5):
        shade = (0.96 if k == 0 else 0.44) * rim_light
        if shade >= DARK:
            r = radius + k * 0.044
            points = tuple((r * x, -k * 0.06, r * z) for x, _, z in _rim())
            p.path(f"ground/rim/{k}", points, 4.0 if k == 0 else 1.8, shade)
