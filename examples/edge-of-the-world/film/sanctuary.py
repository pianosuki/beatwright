"""Clip the rays through the clerestory and the reflection through the circular pool."""

from __future__ import annotations

from functools import cache
from itertools import pairwise
from math import exp, pi, sin, sqrt
from typing import TYPE_CHECKING, NamedTuple, Self

from . import basin, lamp, stone
from .basin import NAVE_RADIUS, WATER, mirror, slow
from .brush import Pen
from .score import DUALITY
from .space import add, cross, dot, ease, film_pose, mix, scale, xz

if TYPE_CHECKING:
    from collections.abc import Callable

    from geomotif.spatial import CameraPose

    from beatwright.author.paths import PathFrame, WorldBatch

    from .space import Point3


type Line = tuple[Point3, Point3]


def _fog(z: float) -> float:
    z = max(0.0, z - 3)
    return 0.19 + 0.81 * exp(-0.00105 * z * z)


@cache
def _openings() -> tuple[tuple[Point3, tuple[Point3, ...]], ...]:
    points = [
        (-stone.WINDOW_RADIUS, stone.WINDOW_SILL, 0.0),
        (stone.WINDOW_RADIUS, stone.WINDOW_SILL, 0.0),
    ]
    points.extend(stone.window_point(j / stone.WINDOW_ARC) for j in range(stone.WINDOW_ARC + 1))
    windows = []
    for bay in range(stone.DRUM_BAYS):
        angle = (2 * bay + 1) * stone.DRUM_HALF_BAY
        normal = xz(1, angle)
        origin = scale(normal, stone.DRUM_FACE)
        horizontal = xz(1, angle + pi / 2)
        corners = tuple(add(add(origin, horizontal, x), (0, y, 0)) for x, y, _ in points)
        windows.append((normal, (*corners, corners[0])))
    return tuple(windows)


def _windows(eye: Point3) -> tuple[tuple[Point3, ...], ...]:
    # Every ray from the camera through an arch lies inside these half spaces.
    result: list[tuple[Point3, ...]] = []
    for normal, corners in _openings():
        if dot(normal, eye) >= stone.DRUM_FACE:
            result.append(())
            continue
        rays = (add(c, eye, -1) for c in corners)
        result.append(tuple(cross(b, a) for a, b in pairwise(rays)))
    return tuple(result)


def _through(planes: tuple[Point3, ...], eye: Point3, a: Point3, b: Point3) -> Line | None:
    if not planes:
        return None
    lo, hi = 0.0, 1.0
    u, v = add(a, eye, -1), add(b, eye, -1)
    for plane in planes:
        start, end = dot(plane, u), dot(plane, v)
        if start < -1e-8:
            if end < -1e-8:
                return None
            lo = max(lo, start / (start - end))
        elif end < -1e-8:
            hi = min(hi, start / (start - end))
        if lo >= hi:
            return None
    return mix(a, b, lo), mix(a, b, hi)


def _cone(eye: Point3, v: Point3) -> Point3:
    h, d = eye[1] - WATER, WATER - v[1]
    return h * v[0] + d * eye[0], NAVE_RADIUS * (h + d), h * v[2] + d * eye[2]


def _quadratic(a: Point3, b: Point3) -> float:
    return a[0] * b[0] + a[2] * b[2] - a[1] * b[1]


def _in_pool(eye: Point3, a: Point3, b: Point3) -> Line | None:
    # Solve the intersection of a reflected segment with the cone through the
    # waterline. Two points outside the pool can still enclose a visible span.
    u, v = _cone(eye, a), _cone(eye, b)
    qa, qb = _quadratic(u, u), _quadratic(v, v)
    if qa <= 0 and qb <= 0:
        return a, b
    delta = add(v, u, -1)
    aa, ab = _quadratic(delta, delta), _quadratic(u, delta)
    disc = ab * ab - aa * qa
    if disc <= 0:
        return None
    if abs(aa) < 1e-8:
        if (qa > 0) == (qb > 0):
            return None
        hit = mix(a, b, min(1.0, max(0.0, -qa / (2 * ab))))
        return (hit, b) if qa > 0 else (a, hit)
    if qa > 0 and qb > 0 and aa < 0:
        return None
    end = sqrt(disc)
    x, y = (-ab - end) / aa, (-ab + end) / aa
    lo = max(0.0, x if aa > 0 else max(x, y)) if qa > 0 else 0.0
    hi = min(1.0, y if aa > 0 else min(x, y)) if qb > 0 else 1.0
    if hi <= lo:
        return None
    return mix(a, b, lo), mix(a, b, hi)


def _wet(v: Point3, ph: float, movement: float) -> Point3:
    x, y, z = v
    return (
        x + sin(1.39 * x + 0.54 * y + ph * 1.1) * 0.031 * movement,
        y,
        z + sin(1.8 * z - 0.71 * y + ph * 0.96) * 0.040 * movement,
    )


def _lighting(mid: Point3) -> tuple[float, float]:
    radial = mid[0] * mid[0] + mid[2] * mid[2]
    return (
        (1.04 if mid[1] > 10.7 else 0.81) + 0.33 * exp(-radial * 0.018),
        0.28 * exp(-0.055 * radial - 0.046 * (mid[1] - 4.3) ** 2),
    )


def _wake_light(mid: Point3) -> float:
    return exp(-3.8 * (mid[1] - basin.LAMP[1]) ** 2)


class Segment(NamedTuple):
    """Static properties are shared by the direct view and the reflection."""

    edge: stone.Edge
    mid: Point3
    grazing: float
    pool: float
    rim: bool


@cache
def _structure(pendant: bool) -> tuple[Segment, ...]:
    g = stone.pendant() if pendant else stone.architecture()
    segments = []
    for i, edge in enumerate(g.edges):
        mid = scale(add(edge.a, edge.b), 0.5)
        grazing, pool = _lighting(mid)
        segments.append(Segment(edge, mid, grazing, pool, g.rim_begin <= i < g.rim_end))
    return tuple(segments)


class _Masonry(NamedTuple):
    """Paint the static architecture in one world batch per camera."""

    view: CameraPose
    batch: WorldBatch
    alpha: float

    def line(self: Self, a: Point3, b: Point3, width: float, opacity: float) -> None:
        """Discard lines below the film's visibility threshold."""
        power = self.alpha * opacity
        if power >= 0.002:
            self.batch.line(a, b, width, opacity=power)


def _walls(p: _Masonry, visibility: float, power: float, join: basin.Join | None) -> None:
    eye, forward = p.view.eye, p.view.forward
    windows = _windows(eye)
    carrying = join and join.carrying()
    for e, mid, grazing, pool, rim in _structure(False):
        if dot(e.normal, add(eye, mid, -1)) < 0 or (carrying and rim):
            continue
        a, b = e.a, e.b
        if e.window_bay >= 0:
            ends = _through(windows[e.window_bay], eye, a, b)
            if ends is None:
                continue
            a, b = ends
            mid = scale(add(a, b), 0.5)
            grazing, pool = _lighting(mid)
        gain = 1.05 * join.tile(mid) if join and carrying and mid[1] < 0.31 else visibility
        z = dot(add(mid, eye, -1), forward)
        light = e.light * _fog(z) * gain * (grazing + power * pool)
        p.line(a, b, e.width * basin.STONE_WIDTH_SCALE, min(1.0, light))


def _reflection(
    p: _Masonry, pendant: bool, t: float, power: float, movement: float, tone: float = 0.0
) -> None:
    if power < 0.004:
        return
    eye, forward = p.view.eye, p.view.forward
    reflected = mirror(eye)
    windows = _windows(reflected)
    for e, mid, _, _, _ in _structure(pendant):
        a, b = e.a, e.b
        if e.reflection == 0 or a[1] <= WATER or b[1] <= WATER:
            continue
        if e.window_bay >= 0:
            ends = _through(windows[e.window_bay], reflected, a, b)
            if ends is None:
                continue
            a, b = ends
        a, b = _wet(mirror(a), t * 0.001, movement), _wet(mirror(b), t * 0.001, movement)
        z = dot(add(scale(add(a, b), 0.5), eye, -1), forward)
        if z < 0.16:
            continue
        result = _in_pool(eye, a, b)
        if result is None:
            continue
        wake = tone * _wake_light(mid)
        opacity = e.light * e.reflection * _fog(z) * power * (0.58 + 0.54 * wake)
        p.line(result[0], result[1], e.width * (0.82 + 0.14 * wake), opacity)


class Reflection(NamedTuple):
    """Author controls for one reflection pass."""

    power: float
    movement: float
    tone: float = 0.0


class MasonryLight(NamedTuple):
    """Exposure shared by the Python and optional Rust painters."""

    alpha: float
    visibility: float
    lamp_power: float
    walls: float
    stone: Reflection
    pendant: Reflection


type Masonry = Callable[[WorldBatch, CameraPose, float, basin.Join | None, MasonryLight], None]


def _python_masonry(
    batch: WorldBatch, view: CameraPose, t: float, join: basin.Join | None, light: MasonryLight
) -> None:
    stonework = _Masonry(view, batch, light.alpha)
    _walls(stonework, light.visibility, light.lamp_power, join)
    _reflection(stonework, False, t, *light.stone)
    _reflection(stonework, True, t, *light.pendant)
    for e, mid, _, _, _ in _structure(True):
        z = dot(add(mid, view.eye, -1), view.forward)
        opacity = light.walls * e.light * _fog(z) * (0.54 + 0.40 * light.lamp_power)
        stonework.line(e.a, e.b, e.width, opacity)


def sanctuary(frame: PathFrame, t: float, masonry: Masonry | None = None) -> None:
    """Meet the moving pool once on the way out and the oculus on the way back."""
    coda = t > 280000
    alpha = ease(286000, 292627, t) if coda else 1.0
    if not alpha:
        return
    join = basin.join_at(t)
    view = join.nave if join else film_pose(basin.camera(t, coda))
    p = Pen(frame, view, DUALITY, alpha)
    power = 1 - slow(294130, 295500, t) if coda else slow(32500, 33877, t)
    turn = slow(301000, 307350, t) if coda else slow(32400, 48600, t)
    tone = slow(lamp.LAST_TONE - 150, lamp.LAST_TONE + 1000, t) if coda else 0.0
    opening = 1.04 if coda else 0.84 + 0.21 * slow(1000, 15500, t)
    walls = join.walls() if join else 1.0
    glass = 1 - join.silver() if join else 1.0
    lamp.halation(p, visibility=opening * walls, lamp_power=power * walls)

    def draw(batch: WorldBatch) -> None:
        light = MasonryLight(
            alpha,
            opening * walls,
            power,
            walls,
            Reflection(glass * turn * (0.62 + 0.15 * tone), 0.86 - 0.46 * tone),
            Reflection(glass * turn * (0.79 + 0.21 * tone), 0.46 - 0.28 * tone, tone),
        )
        (masonry if masonry is not None else _python_masonry)(batch, view, t, join, light)

    frame.world(
        "basilica/architecture",
        view,
        draw,
        depth=False,
        reference_scale=70,
        width_bounds=(0.18, 4.5),
    )
    lamp.waterwork(
        p,
        t,
        coda=coda,
        visible=turn * glass,
        lamp_power=power,
        tone=tone,
        stereo=coda,
        carried=bool(join and join.carrying()),
    )
    p.flush()
    p.alpha *= walls
    lamp.dust(p, t, lamp_power=power, visibility=opening)
    lamp.lights(p, t, coda=coda, turn=turn, lamp_power=power)
    p.flush()
