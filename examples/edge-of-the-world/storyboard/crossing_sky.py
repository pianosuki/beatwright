"""The drifting sky and its constellations above the disk."""

from __future__ import annotations

from dataclasses import replace
from functools import cache
from math import atan2, cos, hypot, pi, sin, sqrt
from typing import TYPE_CHECKING

from film.brush import noise
from film.space import add, cross, dot, ease, film_pose, scale, xz
from geomotif.spatial import Camera

from .crossing_camera import direction, sky_pose
from .project import Plot, screen

if TYPE_CHECKING:
    from film.space import Point3

    from .project import Emit

_SCENE = 1
_SCREEN = film_pose(Camera(focal=700))
type Chain = tuple[tuple[int, Point3, float], ...]


@cache
def _chains() -> tuple[Chain, ...]:
    """Attach five stars to every ninth direction of the spherical atlas."""
    chains = []
    for i in range(0, 1180, 9):
        angle = i * 2.39996322972865
        y = (i + 0.5) / 590 - 1
        lead = xz(sqrt(1 - y * y), angle, y)
        tangent = xz(1, angle + pi / 2)
        up = cross(lead, tangent)
        chain = [(5 * i, lead, noise(37 * (5 * i) + 22))]
        for j in range(1, 5):
            index = 5 * i + j
            h = 0.051 * j + 0.023 * noise(37 * i + j)
            v = 0.032 * sin(i + 1.82 * j) + 0.123 * j * sin(angle) * 0.25
            point = direction(add(add(lead, tangent, h), up, v))
            chain.append((index, point, noise(37 * index + 22)))
        chains.append(tuple(chain))
    return tuple(chains)


def _constellations(emit: Emit, t: int, exposure: float) -> None:
    if exposure < 0.01:
        return
    camera = sky_pose(t)
    p = Plot(emit, _SCENE, camera, exposure)
    for chain in _chains():
        if dot(chain[0][1], camera.forward) < 0.1:
            continue
        previous: Point3 | None = None
        for index, ray, brightness in chain:
            z = dot(ray, camera.forward)
            if z <= 0.2:
                previous = None
                continue
            visible = 1.0
            if camera.eye[1] * ray[1] < 0:
                hit = add(camera.eye, ray, -camera.eye[1] / ray[1])
                visible = ease(19.88, 20.55, sqrt(dot(hit, hit)))
            xy = screen(camera, (dot(ray, camera.right), dot(ray, camera.vertical), z))
            light = visible * (0.31 + 0.60 * brightness) * (0.81 + 0.19 * sin(index + 0.00124 * t))
            size = 1.7 + 2.3 * brightness * brightness
            feature = 9200000 + 2 * index
            p.screen(feature, "dot", xy[0], xy[1], size, size, 0, light)
            if previous is not None and visible > 0.8:
                dx, dy, _ = add(xy, previous, -1)
                x, y, _ = scale(add(xy, previous), 0.5)
                p.screen(feature + 1, "sbar", x, y, hypot(dx, dy), 1.36, atan2(dy, dx), 0.17)
            previous = xy if visible > 0.8 else None


def draw(emit: Emit, t: int) -> None:
    """Emit both sky passes, with the constellation handoff over the disk."""
    if 76000 <= t < 154077:
        gain = ease(76000, 83000, t) * ease(153300, 146800, t) * 0.9
    elif 159000 <= t < 287000:
        gain = ease(159000, 164000, t) * ease(287000, 279000, t)
    else:
        return

    seconds = t * 0.001
    bridge = ease(104500, 108877, t) * ease(136000, 122000, t)
    alpha = gain * (1 - 0.73 * ease(122000, 128500, t) * ease(146000, 138000, t))
    p = Plot(emit, _SCENE, _SCREEN, alpha)
    visible = (
        ease(108500, 104360, t)
        + bridge
        + ease(121000, 129000, t) * ease(153000, 141000, t)
        + ease(163000, 167500, t) * ease(186500, 184000, t) * 0.3
        + ease(187620, 189000, t) * ease(217500, 211000, t) * 0.39
        + ease(219000, 226000, t) * ease(241000, 230000, t) * 0.29
        + ease(251000, 266000, t) * 0.31
    )
    bank = -0.35 + 0.2 * sin(0.4 * seconds)
    p.screen(
        9400000,
        "heaven",
        640 + 60 * cos(seconds * 0.53),
        360 + 57 * sin(0.43 * seconds) - 195 * bridge,
        1860,
        1210,
        bank + (-0.24 - bank) * bridge,
        min(1.0, visible * 0.98),
    )

    if 217000 < t < 280000:
        amount = ease(217000, 225000, t) * ease(280000, 272002, t)
        through = ease(249502, 247627, t) + ease(249502, 252700, t)
        _constellations(emit, t, gain * amount * through * 0.75)
        p = replace(p, alpha=alpha * (1 - 0.61 * amount))
    for i in range(95):
        a = noise(11 * i + 7)
        blink = 0.5 + 0.5 * sin(1.32 * seconds + i)
        size = 1.7 + 1.5 * blink
        p.screen(
            9400001 + i,
            "dot",
            1370 * a - 40 + 26 * sin(0.43 * seconds),
            801 * noise(19 * i + 53) - 40 + 36 * cos(seconds * 0.37),
            size,
            size,
            0,
            0.4 * (0.28 + 0.72 * blink),
        )
