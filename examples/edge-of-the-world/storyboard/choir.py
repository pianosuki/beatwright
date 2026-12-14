"""Draw the choir sprites for scene 2."""

from __future__ import annotations

from dataclasses import replace
from functools import cache
from math import cos, exp, pi, sin, sqrt, tau
from typing import TYPE_CHECKING, NamedTuple

from film import basin
from film.basin import CROWN, LAMP, NAVE_RADIUS, WATER, mirror, slow
from film.lamp import LAST_TONE
from film.sanctuary import _fog, _in_pool, _through, _wet, _windows
from film.space import add, dot, ease, film_pose, scale, xz

from ._choir_light import atmosphere, figures, pool_sprites, water_margin
from ._choir_stone import RIB_REFLECTION, church, pool_ceiling
from .project import Plot, view

if TYPE_CHECKING:
    from film.space import Point3
    from film.stone import Edge, Stone

    from .project import Emit

_COURSES = (
    (7.21, 12.74, 0.49),
    (7.21, 12.86, 0.49),
    (7.34, 13.10, 0.49),
    (7.21, 13.29, 0.49),
    (3.33, CROWN - 0.15, 0.51),
    (3.33, CROWN, 0.76),
    (3.22, CROWN + 0.23, 0.51),
    (3.22, CROWN + 0.54, 0.51),
    (3.22, CROWN + 0.65, 0.51),
)


class _Piece(NamedTuple):
    edge: Edge
    mid: Point3
    length: float
    ambient: float
    falloff: float


def _lighting(at: Point3) -> tuple[float, float]:
    x, y, z = at
    radial = x * x + z * z
    height = y - 4.3
    return (
        (1.04 if y > 10.7 else 0.81) + 0.33 * exp(-0.018 * radial),
        exp(-0.055 * radial - 0.046 * (height * height)),
    )


def _stone_light(at: Point3, lamp_power: float) -> float:
    ambient, falloff = _lighting(at)
    return ambient + lamp_power * 0.28 * falloff


@cache
def _pieces(first: int) -> tuple[bool, tuple[_Piece, ...]]:
    # Feature numbers stay fixed across the direct view and its return.
    g = church()
    stone = {
        200000: g.dome_ribs,
        210000: g.carving,
        220000: g.drum,
        230000: g.nave_shell,
        240000: g.nave_carving,
        250000: g.floor,
        260000: g.lantern,
        290000: g.recess,
    }[first]
    parts = []
    for edge in stone.edges:
        mid = scale(add(edge.a, edge.b), 0.5)
        delta = add(edge.b, edge.a, -1)
        parts.append(_Piece(edge, mid, sqrt(dot(delta, delta)), *_lighting(mid)))
    return any(e.window_bay >= 0 for e in stone.edges), tuple(parts)


def _strokes(
    p: Plot,
    first: int,
    visibility: float,
    lamp_power: float,
    detail: float = 1.0,
    minimum: float = 0.0,
    *,
    pendant: bool = False,
    join: basin.Join | None = None,
) -> None:
    if detail * visibility * p.alpha < 0.016:
        return
    eye = p.cam.eye
    contains_windows, parts = _pieces(first)
    windows = _windows(eye) if contains_windows else ()
    for i, (edge, mid, length, ambient, falloff) in enumerate(parts):
        a, b = edge.a, edge.b
        delta_eye = add(eye, mid, -1)
        if dot(edge.normal, delta_eye) < 0:
            continue
        if edge.window_bay >= 0:
            ends = _through(windows[edge.window_bay], eye, a, b)
            if ends is None:
                continue
            a, b = ends
            delta = add(b, a, -1)
            length = sqrt(dot(delta, delta))
        z = -dot(delta_eye, p.cam.forward)
        coverage = join.tile(mid) if join else 1.0
        if minimum > 0:
            span = length * p.cam.focal / max(1.0, z)
            coverage = ease(minimum * 0.72, minimum, span)
            if coverage < 0.04:
                continue
        light = 1.0 if pendant else ambient + lamp_power * 0.28 * falloff
        opacity = edge.light * _fog(z) * visibility * light * detail * coverage
        p.line(first + i, a, b, edge.width * (1.0 if pendant else 1.16), min(1.0, opacity))


def _water_strokes(
    p: Plot,
    stone: Stone,
    first: int,
    t: int,
    power: float,
    movement: float,
    tone: float = 0.0,
    *,
    pendant: bool = False,
    polish: float = 0.0,
    dome_edges: int = 0,
) -> None:
    phase = t * 0.001
    eye = p.cam.eye
    for i, edge in enumerate(stone.edges):
        if edge.a[1] <= WATER or edge.b[1] <= WATER or (pendant and edge.reflection < 0.69):
            continue
        a = _wet(mirror(edge.a), phase, movement)
        b = _wet(mirror(edge.b), phase, movement)
        z = view(p.cam, scale(add(a, b), 0.5))[2]
        if z < 0.16:
            continue
        ends = _in_pool(eye, a, b)
        if ends is None:
            continue
        height = (edge.a[1] + edge.b[1]) * 0.5 - LAMP[1]
        wake = tone * exp(-3.8 * (height * height))
        gain = 0.67 + 0.54 * wake if pendant else 1.31
        width = edge.width * (0.82 + 0.14 * wake)
        if polish > 0:
            if pendant:
                gain *= 1 - polish if edge.reflection < 0.78 else 1 + (1.14 - 1) * polish
                width *= 1 + (1.10 - 1) * polish
            elif i < dome_edges:
                gain *= 1 - polish * (0.70 if edge.reflection == RIB_REFLECTION else 1.0)
            else:
                gain *= 1 + (1.18 - 1) * polish
                width *= 1 + (1.16 - 1) * polish
        p.line(first + i, *ends, width, edge.light * edge.reflection * _fog(z) * power * gain)


def _course_chords(
    p: Plot,
    first: int,
    radius: float,
    y: float,
    opacity: float,
    visibility: float,
    lamp_power: float,
) -> None:
    a = xz(radius, 0.0, y)
    for i in range(80):
        b = xz(radius, tau * (i + 1) / 80, y)
        mid = scale(add(a, b), 0.5)
        value = min(
            1.0, opacity * visibility * _stone_light(mid, lamp_power) * _fog(view(p.cam, mid)[2])
        )
        if value * p.alpha >= 0.006:
            p.line(first + i, a, b, 1.88, value)
        a = b


def _course(
    p: Plot,
    feature: int,
    radius: float,
    y: float,
    opacity: float,
    visibility: float,
    lamp_power: float,
) -> None:
    center = (0.0, y, 0.0)
    value = min(
        1.0, opacity * visibility * _stone_light(center, lamp_power) * _fog(view(p.cam, center)[2])
    )
    if value * p.alpha >= 0.006:
        p.ring(feature, center, (radius, 0, 0), (0, 0, radius), value)


def _courses(
    p: Plot,
    t: int,
    visibility: float,
    lamp_power: float,
    carried: bool,
) -> None:
    # Switch to short chords before the back of the drum reaches the eye plane.
    segments = ease(21900, 24800, t) if t < basin.SANCTUARY_END else ease(299850, 301750, t)
    for j, (radius, y, opacity) in enumerate(_COURSES):
        chords = segments if j < 4 else 0.0
        if chords > 0:
            _course_chords(p, 9400 + 80 * j, radius, y, opacity * chords, visibility, lamp_power)
        if chords < 1:
            _course(p, 9000 + j, radius, y, opacity * (1 - chords), visibility, lamp_power)
    if not carried:
        for j, rim in enumerate(basin.MOULDING):
            _course(p, 9020 + j, rim.radius, rim.height, rim.opacity, visibility, lamp_power)


def _reflected_ring(
    p: Plot,
    feature: int,
    t: int,
    at: Point3,
    u: Point3,
    v: Point3,
    opacity: float,
    visibility: float,
    movement: float,
) -> None:
    phase = t * 0.001
    center = _wet(mirror(at), phase, movement)
    value = min(1.0, opacity * visibility * 0.73 * _fog(view(p.cam, center)[2]))
    u = add(_wet(mirror(add(at, u)), phase, movement), center, -1)
    v = add(_wet(mirror(add(at, v)), phase, movement), center, -1)
    margin = NAVE_RADIUS
    for j in range(16):
        a = j * tau / 16
        margin = min(margin, water_margin(p.cam.eye, add(add(center, u, cos(a)), v, sin(a))))
    value *= ease(0.10, 0.32, margin)
    if value * p.alpha >= 0.006:
        p.ring(feature, center, u, v, value)


def _reflections(p: Plot, t: int, turn: float, tone: float, polish: float) -> None:
    stone = church()
    power, movement = turn * (0.62 + 0.15 * tone), 0.86 - 0.46 * tone
    lamp_power, lamp_movement = turn * (0.79 + 0.21 * tone), 0.46 - 0.28 * tone
    _water_strokes(
        p,
        stone.reflection,
        270000,
        t,
        power,
        movement,
        polish=polish,
        dome_edges=stone.dome_reflection_edges,
    )
    if polish > 0:
        _water_strokes(p, pool_ceiling(), 274000, t, power * polish, movement)
    _water_strokes(
        p, stone.lantern, 280000, t, lamp_power, lamp_movement, tone, pendant=True, polish=polish
    )
    if polish > 0:
        for j, (radius, y, opacity) in enumerate(
            ((0.18, -1.05, 0.44), (0.28, -0.83, 0.36), (0.18, 1.05, 0.44), (0.28, 1.15, 0.36))
        ):
            _reflected_ring(
                p,
                281000 + j,
                t,
                add(LAMP, (0, y, 0)),
                (radius, 0, 0),
                (0, 0, radius),
                opacity,
                lamp_power * polish,
                lamp_movement,
            )
        _reflected_ring(
            p,
            281004,
            t,
            add(LAMP, (0, 1.31, 0)),
            (0.135, 0, 0),
            (0, 0.135, 0),
            0.48,
            lamp_power * polish,
            lamp_movement,
        )
    if polish < 1:
        for j in (2, 5, 7):
            radius, y, opacity = _COURSES[j]
            _reflected_ring(
                p,
                109000 + j,
                t,
                (0, y, 0),
                (radius, 0, 0),
                (0, 0, radius),
                opacity,
                power * (1 - polish),
                movement,
            )


def _suspension(p: Plot, lamp_power: float) -> None:
    for j in range(3):
        a = pi / 6 + j * tau / 3
        start = add(LAMP, xz(0.10, a, 1.43))
        end = xz(3.29, a, CROWN - 0.19)
        delta = add(end, start, -1)
        for i in range(5):
            u = 0.011 + i * 0.011
            center = add(add(start, delta, u), (0, -0.57 * sin(pi * u), 0))
            p.ring(
                291000 + j * 10 + i,
                center,
                xz(0.067, a + pi / 2),
                (0, 0.096, 0),
                0.61 * (0.56 + 0.44 * lamp_power),
            )
    p.ring(291100, add(LAMP, (0, 1.31, 0)), (0.135, 0, 0), (0, 0.135, 0), 0.68)


def _basilica(
    p: Plot,
    t: int,
    exposure: float,
    lamp_power: float,
    turn: float,
    tone: float,
    polish: float,
    join: basin.Join | None,
) -> None:
    detail = 0.035 + 0.965 * ease(415, 625, p.cam.focal)
    _strokes(p, 290000, exposure, lamp_power)
    _suspension(p, lamp_power)
    _strokes(p, 200000, exposure, lamp_power)
    _strokes(p, 210000, exposure, lamp_power, 0.55 + 0.45 * detail, 5.8)
    _strokes(p, 220000, exposure, lamp_power, 0.48 + 0.52 * detail, 13)
    _strokes(p, 230000, exposure, lamp_power, 0.32 + 0.68 * detail, 34 - 11 * detail)
    _strokes(p, 240000, exposure, lamp_power, detail, 24 - 8 * detail)
    _strokes(
        p,
        250000,
        1.05 if join else exposure,
        lamp_power,
        0.70 + 0.30 * detail,
        join=join,
    )
    _strokes(
        p,
        260000,
        (0.54 + 0.40 * lamp_power) * (join.walls() if join else 1.0),
        lamp_power,
        1.0,
        9 - 3 * detail,
        pendant=True,
    )
    carried = join is not None and join.carrying()
    _courses(p, t, 1.05 if join and not carried else exposure, lamp_power, carried)
    if turn > 0.007:
        _reflections(p, t, turn, tone, polish)


def draw(emit: Emit, t: int) -> None:
    """Emit raw scene 2 sprites at song millisecond t.

    Accepts any song time. During the waterline shot the shared Join supplies
    the nave camera and determines when the pool takes over the carried shapes.
    The caller assigns track ownership and packages the sprites.
    """
    coda = t >= 286000
    if t < 0 or (basin.SANCTUARY_END <= t < 286000) or t > 311200:
        return
    join = basin.join_at(t)
    alpha = ease(286000, 292627, t) if coda else 1 - ease(48500, 51000, t)
    if join:
        alpha = 1.0
    if alpha <= 0:
        return
    p = Plot(emit, 2, join.nave if join else film_pose(basin.camera(t, coda)), alpha)
    lamp_power = 1 - slow(294130, 295500, t) if coda else slow(32500, 33877, t)
    turn = slow(301000, 307350, t) if coda else slow(32400, 48600, t)
    tone = slow(LAST_TONE - 150, LAST_TONE + 1000, t) if coda else 0.0
    exposure = 1.04 if coda else 0.84 + 0.21 * slow(1000, 15500, t)
    polish = 0.0 if coda else slow(40200, 42900, t)
    silver = 1 - join.silver() if join else 1.0
    walls = join.walls() if join else 1.0
    _basilica(p, t, exposure * walls, lamp_power, turn * silver, tone, polish, join)
    pool_sprites(
        p, t, coda, turn * silver, lamp_power, tone, polish, join is not None and join.carrying()
    )
    p = replace(p, alpha=p.alpha * walls)
    atmosphere(p, t, exposure, lamp_power)
    figures(p, t, coda, turn, lamp_power)
