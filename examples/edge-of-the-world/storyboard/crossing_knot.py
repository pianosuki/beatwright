"""Wind three trefoils and resolve their flight into an impossible triangle."""

from __future__ import annotations

from itertools import pairwise
from math import cos, exp, pi, sin, sqrt, tau
from typing import TYPE_CHECKING

from film.second import PEAK
from film.space import add, cross, ease, mix, pitch, polar, roll, scale

from .crossing_camera import direction, road_pose
from .project import Plot, screen, view

if TYPE_CHECKING:
    from film.space import Point3

    from .project import Emit

_SCENE = 11
_SLICES = 72
_PANELS = ((3, 4, 2), (4, 1, 2), (4, 6, 1), (4, 5, 6), (1, 6, 0), (0, 6, 7), (0, 7, 8))
_RETURN = tuple(polar(3.29, pi * 0.5 - tau * j / 5, 6.74) for j in PEAK.reply.order)


def _trefoil(p: Plot, s: float, beat: float, canopy: float, layer: int) -> None:
    if canopy * p.alpha < 0.016:
        return
    depth = layer * 18.0 - 21
    tilt = 0.34 * sin(s + layer)
    bank = -0.46 * s + layer * 0.76
    first = layer * 1000

    def path(u: float) -> Point3:
        a = u * tau
        curve = polar(9.7 + 5.4 * cos(3 * a), 2 * a, 6.5 * sin(3 * a))
        return add(roll(pitch(curve, tilt), bank), (0, 0, depth))

    def section(u: float) -> tuple[Point3, tuple[Point3, ...]]:
        center = path(u)
        tangent = direction(add(path(u + 0.001), path(u - 0.001), -1))
        x = direction(cross(tangent, (0, 0, 1)))
        y = cross(x, tangent)
        radius = 0.89 + 0.48 * cos(3 * tau * u + s)
        rails = tuple(add(center, axis, radius) for axis in (x, scale(x, -1), y, scale(y, -1)))
        return center, rails

    sections = (section(i / _SLICES) for i in range(_SLICES + 1))
    for i, ((center, rails), (_, next_rails)) in enumerate(pairwise(sections)):
        u = i / _SLICES
        for k, (a, b) in enumerate(zip(rails, next_rails, strict=True)):
            p.line(
                first + 100 * k + i,
                a,
                b,
                2.12 if k < 2 else 1.3,
                canopy * (0.91 if k < 2 else 0.51),
            )
        wave = (0.5 + 0.5 * cos(9 * tau * u - 6.702 * s)) ** 5
        p.ring(
            first + 400 + i,
            center,
            add(rails[0], center, -1),
            add(rails[2], center, -1),
            canopy * (0.45 + 0.43 * wave),
        )
        if i % 6 == 0:
            p.star(first + 500 + i, center, 3 + beat * 2, 0.73 * canopy)
    for k in range(5):
        p.star(first + 600 + k, path(k / 5 + s * 0.14), 4.3 + 2.5 * beat, canopy)


def _arm(
    depth: float, phase: float, bank: float, release: float
) -> tuple[tuple[Point3, ...], Point3, Point3]:
    side = 56.0
    h = side * sqrt(3) / 2
    a, b = 4 * side, 5 * side / sqrt(3)
    seam: tuple[Point3, ...] = (
        (-a, -b, 0.0),
        (-a + side * 0.5, h - b, 0.0),
        (a - 1.5 * side, h - b, 0.0),
        (a - 2 * side, 2 * h - b, 0.0),
    )
    drift = polar(5 * release, pi * 0.5 - phase)

    def world(point: Point3) -> Point3:
        x, y, _ = roll(point, -phase)
        panel = scale((x, y, 670), depth / 670)
        return add(roll(panel, bank), drift)

    shape = (
        *(world(q) for q in reversed(seam)),
        world((a, -b, 0.0)),
        *(world(roll(q, tau / 3)) for q in seam),
    )
    return shape, world((0, -b, 0)), world((-a + 0.5 * side, -b, 0))


def _triangle(p: Plot, t: int, opening: float) -> None:
    release = ease(194900, 202200, t)
    facets = Plot(p.emit, p.scene, p.cam)
    line, star, panel = 10000, 12000, 18000
    for j, (depth, tone) in enumerate(((18.0, 0.34), (12.0, 0.085), (7.8, 0.56))):
        shape, joint, flare_start = _arm(depth, j * tau / 3, release * (j - 1) * 0.83, release)
        projected = [view(p.cam, q) for q in shape]
        if any(q[2] < 0.2 for q in projected):
            continue
        pixels = [screen(p.cam, q) for q in projected]
        age = t - PEAK.triangle.times[PEAK.triangle.order.index(j)]
        hit = exp(-age / 378) if age >= 0 else 0.0

        # The face has already absorbed the shot fade. Its facets share the
        # same screen seam even though the three arms occupy different planes.
        light = p.alpha * opening * (tone + 0.31 * hit)
        for a, b, c in _PANELS:
            facets.triangle(panel, pixels[a], pixels[b], pixels[c], light)
            panel += 2
        for k, start in enumerate(shape):
            end = shape[(k + 1) % len(shape)]
            p.line(line, start, end, 2.9 * depth / 10, opening * (0.8 + 0.2 * hit))
            line += 1
        p.star(star, joint, (3.3 + 2.6 * hit) * depth / 10, opening)
        p.star(star + 1, mix(flare_start, shape[4], 1 - hit), depth / 2, opening * hit)
        star += 2


def draw(emit: Emit, t: int) -> None:
    """Emit the knot, its return star and the triangle during scene 11."""
    if not 187080 <= t < 199080:
        return
    alpha = ease(187604, 187690, t) * ease(199080, 196405, t)
    if alpha == 0:
        return
    p = Plot(emit, _SCENE, road_pose(t), alpha)
    s = (t - 187627) * 0.001
    align = ease(190167, 193020, t)
    opening = ease(191340, 193218, t) * ease(198611, 196274, t)
    canopy = (1 - 0.9 * align) * ease(197320, 195040, t)
    gain = min(1.0, max(0.0, s / 0.632)) ** 0.51
    beat = PEAK.pulse(t, 136)
    for layer in range(3):
        _trefoil(p, s, beat, canopy, layer)
    if opening > 0.001:
        _triangle(p, t, opening)
    light = ease(193252, 192925, t)
    for j, note in enumerate(PEAK.reply.times):
        if t < note:
            break
        start = _RETURN[j]
        tip = mix(start, _RETURN[(j + 1) % len(_RETURN)], ease(0, 225, t - note))
        p.line(3200 + j, start, tip, 2.45, light)
        p.star(3300 + j, start, 3.6, light)
        p.star(3400 + j, tip, 3, light)
    p.star(3600, (0, 0, 12), 5.2 + beat * 3, 1 - 0.89 * align)
    p.screen(3700, "star", 640, 360, 380, 380, 0, 1 - gain)
