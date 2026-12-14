"""Small constellations seen through the knot and above the disk."""

from __future__ import annotations

from bisect import bisect_left
from functools import cache
from math import cos, dist, exp, fmod, pi, sin, sqrt, tau
from typing import TYPE_CHECKING

from .brush import light, noise
from .space import add, cross, dot, ease, mix, unit, xz
from .wake import Mark

if TYPE_CHECKING:
    from collections.abc import Iterator

    from geomotif.spatial import Point3

    from .brush import FigurePen, Pen


def _directions() -> Iterator[tuple[int, Point3, float]]:
    # Use fixed directions on a sphere. Every ninth point leads a chain of five.
    for i in range(1180):
        a = i * 2.39996322972865
        y = (i + 0.5) / 590 - 1
        direction = xz(sqrt(1 - y * y), a, y)
        yield 5 * i, direction, noise(37 * 5 * i + 22)
        if i % 9 == 0:
            tangent = xz(1, a + pi / 2)
            up = cross(direction, tangent)
            for j in range(1, 5):
                h = 0.051 * j + 0.023 * noise(37 * i + j)
                v = 0.032 * sin(i + 1.82 * j) + 0.123 * j * sin(a) * 0.25
                yield (
                    5 * i + j,
                    unit(add(add(direction, tangent, h), up, v)),
                    noise(37 * (5 * i + j) + 22),
                )


@cache
def _stars() -> tuple[tuple[int, Point3, float], ...]:
    return tuple(_directions())


def atlas(p: Pen, t: float, gain: float, *, floor_radius: float = 0.0) -> None:
    """Hide stars where the line of sight passes through the disk."""
    if gain <= 0.005:
        return
    p.flush()
    view = p.view
    right, up, forward = view.right, view.vertical, view.forward
    previous = None
    for j, d, b in _stars():
        last = previous if j % 5 else None
        previous = None
        z = dot(d, forward)
        if z < 0.2:
            continue
        x = 640 + dot(d, right) * view.focal / z
        y = 360 - dot(d, up) * view.focal / z
        if not -38 <= x <= 1318 or not -38 <= y <= 758:
            continue
        visibility = 1.0
        if floor_radius > 0 and view.eye[1] * d[1] < 0:
            hit = add(view.eye, d, -view.eye[1] / d[1])
            visibility = ease(floor_radius - 0.12, floor_radius + 0.55, dist(hit, (0, 0, 0)))
        power = (
            visibility * gain * (0.31 + 0.6 * b) * (0.81 + 0.19 * sin(j + 0.00124 * t)) * p.alpha
        )
        if power < 0.01:
            continue
        name = f"atlas/{j}"
        if j % 61 == 0:
            light(p.frame, name, Mark(x, y, 1.25 + 1.4 * b, power))
        else:
            if b > 0.84:
                p.frame.glow(name + "/aura", x, y, 10, opacity=0.25 * power)
            p.frame.disk(name, x, y, 0.54 + b * b * 1.19, opacity=power)
        if visibility > 0.8:
            previous = (x, y, 0.86)
            if last:
                p.frame.stroke(
                    name + "/tie",
                    (last, previous),
                    opacity=0.19 * gain * p.alpha,
                    response="bright",
                )


def veil(
    p: Pen, center: Point3, along: Point3, up: Point3, seconds: float, level: float, seed: int
) -> None:
    """Keep the eddies local to the structure as the camera comes and goes."""
    if level < 0.003:
        return
    depth = unit(cross(along, up))
    height = dist(up, (0, 0, 0))
    for i in range(218):
        u = noise(33 * i + seed)
        a = u * tau
        f = noise(i * 145 + seed * 5)
        age = fmod(20 + f + seconds * (0.055 + 0.03 * u), 1)
        swirl = a * 2 + seconds * 0.26
        pos = add(center, along, u - 0.5 + 0.072 * sin(swirl + age * 4.4))
        pos = add(pos, up, age - 0.52 + 0.18 * cos(swirl * 1.5))
        pos = add(pos, depth, 1.24 * sin(a + 0.28 * seconds) + 0.51 * cos(2 * swirl))
        power = sin(pi * age) * level
        name = f"veil/{seed}/{i}"
        if i < 64:
            ink = 0.051 * power * p.alpha
            if ink <= 0.002:
                continue
            q = p.view.project_point(pos)
            if q is None or q.depth < 1:
                continue
            p.flush()
            radius = min(100.0, max(8.0, q.scale * height * 0.37))
            p.frame.glow(name, 640 + q.x, 360 - q.y, radius, opacity=ink)
        else:
            p.point(
                name,
                pos,
                (1.65 + 2.64 * noise(i + seed)) * height / 6,
                power * 0.8,
                12 if i % 8 == 0 else 0,
            )


def motif(
    p: FigurePen,
    t: float,
    at: int,
    notes: tuple[int, ...],
    center: Point3,
    u: Point3,
    v: Point3,
    phase: float,
    ink: float,
    width: float,
    *,
    steps: tuple[int, int] = (-2, -1),
    triangle_offset: float = -pi,
    finish: bool = False,
    walk: tuple[tuple[Point3, float], ...] = (),
) -> None:
    """Place a reply on any plane. Only the eight active attacks advance the pen."""
    if not at <= t <= at + 3550:
        return
    i = bisect_left(notes, at)
    j = bisect_left(notes, at + 1875)
    phrase = notes[i : i + 5] + notes[j : j + 3]
    if len(phrase) != 8 or phrase[0] != at:
        raise ValueError(f"Missing an eight-note reply at {at} ms")
    for k, step in enumerate(steps):
        if k and finish:
            break
        times = phrase[5:] if k else phrase[:5]
        n = len(times)
        root = phase + triangle_offset if k else phase
        fade = ease(times[-1] + (670 if k else 492), times[-1] + 265, t)
        if not k and walk:
            fade = ease(620, 410, t - times[-1])
        if finish:
            fade *= ease(245752, 245470, t)
        # Reserve the five star strokes even during the triangle. Both renderers
        # discard dark ink, but the sprite version needs stable indices.
        sites = []
        for j in range(n):
            angle = root - tau * j * step / n
            sites.append(add(add(center, u, cos(angle)), v, sin(angle)))
        if not k and walk:
            sites = [point for point, _ in walk]
        for j, note in enumerate(times):
            dt = t - note
            if dt < 0:
                break
            a = sites[j]
            span = walk[j][1] if not k and walk else 234.375
            head = mix(a, sites[(j + 1) % n], ease(0, span, dt))
            life = fade * ink
            name = f"reply/{note}"
            p.line(name, a, head, width, life * (0.66 + 0.34 * exp(-dt / 430)))
            p.star(name + "/start", a, width * 0.82, life * 0.9)
            p.star(name + "/head", head, width * 1.04, life * exp(-dt / 254))
