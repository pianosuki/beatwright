"""Carry the curved city into the maker credit."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import replace
from functools import cache
from itertools import pairwise
from math import cos, exp, pi, sin, tau
from pathlib import Path
from typing import TYPE_CHECKING

from geomotif.spatial import Camera, CameraPose
from PIL import Image

from .brush import Pen, noise
from .citypen import CityPen
from .cityview import BASE_Y, Terrain, last_glint, vantage, view_point
from .score import DUALITY
from .space import add, cross, ease, film_pose, mix, pitch, roll, scale, unit, yaw

if TYPE_CHECKING:
    from beatwright.author.paths import PathFrame, WorldBatch

    from .brush import FigurePen
    from .space import Point3

type Quad = tuple[Point3, Point3, Point3, Point3]

_ORIGIN = (0.0, 0.0, 0.0)
_FOCAL = 700.0
_SIGNATURE_DEPTH = 10.0
_MASK_WIDTH = 1280
_MASK_HEIGHT = 280
_MASK_TOP = 220
_CURB = Terrain()

# Each cap attack cues the strokes of one glyph group.
_GROUP_STARTS = (0, 10, 19, 28, 32, 36, 40, 42, 51, 57)
_CAP_ATTACKS = (152002, 152353, 152705, 153056, 153173, 153408, 153525, 153642, 153759, 153877)

# The vault pickup and subsequent strokes, with song times and unit directions.
_VAULT = (
    (153056, 0.0, 1.0),
    (153173, 0.0, 1.0),
    (153408, 0.590016589, -0.807391122),
    (153525, -0.949721782, 0.313095093),
    (153642, 0.949721782, 0.313095093),
    (153759, -0.590016589, -0.807391122),
    (153877, 0.0, 1.0),
)

_LETTERS = (
    (-27, -3, -27, 3),
    (-27, 3, -24, 3),
    (-24, 3, -23, 2),
    (-23, 2, -23, 1),
    (-23, 1, -24, 0),
    (-24, 0, -27, 0),
    (-24, 0, -23, -1),
    (-23, -1, -23, -2),
    (-23, -2, -24, -3),
    (-24, -3, -27, -3),
    (-21, -1, -17, -1),
    (-17, -1, -17, 0),
    (-17, 0, -18, 1),
    (-18, 1, -20, 1),
    (-20, 1, -21, 1),
    (-21, 1, -21, -2),
    (-21, -2, -20, -3),
    (-20, -3, -18, -3),
    (-18, -3, -17, -3),
    (-15, 0, -14, 1),
    (-14, 1, -12, 1),
    (-12, 1, -11, 0),
    (-11, 0, -11, -3),
    (-11, 0, -15, -1),
    (-15, -1, -15, -2),
    (-15, -2, -14, -3),
    (-14, -3, -12, -3),
    (-12, -3, -11, -2),
    (-7, 3, -7, -2),
    (-7, -2, -6, -3),
    (-6, -3, -5, -3),
    (-9, 1, -5, 1),
    (-3, 0, -2, -3),
    (-2, -3, -1, -2),
    (-1, -2, 0, -3),
    (0, -3, 1, 0),
    (3, -3, 3, 0),
    (3, -1, 4, 0),
    (4, 0, 5, 0),
    (5, 0, 7, 0),
    (9, 0, 9, -3),
    (9, 3, 9, 2),
    (15, 0, 15, -4),
    (15, -4, 14, -5),
    (14, -5, 12, -5),
    (12, -5, 11, -4),
    (15, 0, 11, 0),
    (11, 0, 11, -2),
    (11, -2, 12, -3),
    (12, -3, 14, -3),
    (14, -3, 15, -2),
    (17, 3, 17, -3),
    (17, -1, 18, 0),
    (18, 0, 19, 0),
    (19, 0, 20, 0),
    (20, 0, 21, -1),
    (21, -1, 21, -3),
    (25, 3, 25, -2),
    (25, -2, 26, -3),
    (26, -3, 27, -3),
    (23, 1, 27, 1),
)


@cache
def _mask_pixels(uhd: bool = False) -> bytes:
    density = 3 if uhd else 1
    name = "signature-3x.png" if uhd else "signature.png"
    with Image.open(Path(__file__).with_name(name)) as image:
        if image.mode != "L" or image.size != (_MASK_WIDTH * density, _MASK_HEIGHT * density):
            raise ValueError(f"Unexpected dimensions or mode for {name}")
        return image.tobytes()


def _fold(point: Point3, camera: Camera | CameraPose, factor: float) -> Point3:
    # Preserve the projection ray when converting to the signature camera.
    x, y, z = scale(view_point(camera, point), factor)
    return x * camera.focal / _FOCAL, y * camera.focal / _FOCAL, z - _SIGNATURE_DEPTH


def _flash(age: float, decay: float) -> float:
    return exp(-age / decay) if age >= 0 else 0.0


def _vault(pen: FigurePen, t: float, name: str) -> None:
    finish = t - _VAULT[-1][0]
    if t < _VAULT[0][0] or finish >= 765:
        return

    draw = ease(153056, 154077, t)
    away = ease(154077, 154909, t)
    radius = 11.03 + 0.32 * draw
    plane = (0.0, -0.82 + 0.53 * away, 15 - draw + 9 * away)
    x_axis = yaw((radius, 0, 0), 0.09 - 0.126 * draw)
    y_axis = pitch((0, radius, 0), 0.051)
    tips = tuple(add(add(plane, x_axis, x), y_axis, y) for _, x, y in _VAULT)
    gain = ease(765, 154, finish) * 0.92
    size = 2.42

    pen.star(name + "/pickup", tips[0], size * 3.98, gain * _flash(t - _VAULT[0][0], 217))
    for i in range(1, len(_VAULT) - 1):
        at = _VAULT[i][0]
        if t < at:
            break
        a, b = tips[i : i + 2]
        age = t - at
        u = min(1.0, age / (_VAULT[i + 1][0] - at))
        end = mix(a, b, 0.74 * u + 0.26 * ease(0, 1, u))
        flashback = 0.73 + 0.27 * _flash(age, 260) + 0.22 * _flash(finish, 110)
        edge = f"{name}/{i}"
        pen.line(edge, a, end, 1.48 * size, gain * flashback)
        pen.line(edge + "/tip", mix(a, end, 0.77), end, 2.08 * size, gain * 0.66 * (1 - u))
        pen.star(edge + "/head", a, size * 3.18, gain * (0.48 + 0.52 * _flash(age, 184)))
        if u < 1:
            pen.star(edge + "/light", end, size * 3.48, gain)
    if finish >= 0:
        pen.star(name + "/finish", tips[-1], size * 4.26, gain * _flash(finish, 180))


def _kerbs(pen: Pen, t: float) -> None:
    pick = min(t, 154499.0)
    city = vantage(pick)
    link = ease(150300, 152005, t) * ease(155920, 154350, t)
    seconds = (t - 153877) * 0.001
    room = Camera(eye=(0, 0, -12.5 + 0.38 * cos(0.45 * seconds)), focal=676)
    for j in range(10):
        z = -8 + j * 1.82
        radius = 5.5 + 0.3 * cos(0.72 * j + seconds)
        angle = 0.04 * sin(seconds * 0.3 + 0.5 * j)
        extent = 148 + (211 - 148) * sin((j + 3) * pi / 24)
        u = ease(151325 + j * 145, 153795 + j * 145, t)
        corners = tuple(
            roll((x * 1.46 * radius, y * radius, z), angle)
            for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1))
        )
        points: list[Point3] = []
        for k in range(33):
            side, step = divmod(k, 8)
            block = mix(corners[side % 4], corners[(side + 1) % 4], step / 8)
            point = _fold(block, room, 1)
            if u < 1:
                edge = _CURB.land((k / 16 - 1) * extent, BASE_Y, 222 + 18 * (j + 3))
                point = mix(_fold(edge, city, 0.052), point, u)
            points.append(point)

        for k, (previous, point) in enumerate(pairwise(points), 1):
            name = f"maker/kerb/{j}/{k}"
            pen.line(name, previous, point, 1.17 if k % 4 else 1.8, link * (0.46 - 0.021 * j))
            if k % 4 == 0:
                pen.point(name + "/bead", point, 1.7, 0.64 * link, 7)
    here = _fold(last_glint(pick), city, 0.026)
    converge = ease(152002, 154077, t)
    pen.star("maker/kerb/lamp", mix(here, _ORIGIN, converge), 3.5 + 3 * converge, link)


def _glyph(x: int, y: int) -> Point3:
    return x * 0.188, y * 0.188 + 0.06, 0.0


def _along(camera: CameraPose, point: Point3, depth: float) -> Point3:
    direction = add(scale(camera.right, point[0]), camera.vertical, point[1])
    ray = add(camera.forward, direction, 70 / camera.focal)
    return add(camera.eye, ray, depth)


def _box(camera: CameraPose, a: Point3, b: Point3, span: Point3, depth: float) -> Quad:
    return (
        _along(camera, add(a, span, -1), depth),
        _along(camera, add(b, span, -1), depth),
        _along(camera, add(b, span), depth),
        _along(camera, add(a, span), depth),
    )


def _pillars(walls: CityPen, final: CameraPose, t: float, u: float, release: float) -> None:
    for i, (ax, ay, bx, by) in enumerate(_LETTERS):
        a, b = _glyph(ax, ay), _glyph(bx, by)
        span = scale(unit(cross(add(b, a, -1), (0, 0, 1))), 0.062 * (1 - release))
        front = 33 + 76 * noise(197 * i + 5)
        back = front + 31 + 29 * noise(721 * i)
        pickup = _CAP_ATTACKS[bisect_right(_GROUP_STARTS, i) - 1]
        on = ease(pickup, pickup + 235, t)
        level = ease(147314, 150127, t) * (0.53 + 0.15 * noise(73 * i) + 0.31 * on)

        name = f"maker/pillar/{i}"
        base, top = _box(final, a, b, scale(span, 1.45), back), _box(final, a, b, span, front)
        margin = 0.075 + 0.045 * noise(23 * i)
        for k in range(4):
            h = (k + 1) % 4
            walls.face(
                f"{name}/side/{k}",
                (base[k], base[h], top[h], top[k]),
                margin + h * 0.045 + 0.045 * on,
            )
            walls.line(
                f"{name}/post/{k}", base[k], top[k], 4.9, level * (0.5 if k % 2 else 0.84) * (1 - u)
            )
        walls.face(name + "/cap", top, 0.21 + 0.3 * on + 0.37 * u)
        for k in range(7):
            depth = back + (front - back) * (k / 6)
            hull = _box(final, a, b, scale(span, 1.45 - 0.45 * k / 6), depth)
            rim = k in (0, 6)
            for m in range(4):
                if rim or m % 2 or k == 4:
                    walls.line(
                        f"{name}/rib/{k}/{m}",
                        hull[m],
                        hull[(m + 1) % 4],
                        6.4 if k == 6 else 4.5,
                        level * (0.91 if rim else 0.48) * (1 - release),
                    )


def _cap(pen: Pen, name: str, a: Point3, b: Point3, width: float, light: float) -> None:
    # The same diagonal passes through two lenses. Project directly from
    # world space so the writing retains the exact direction of its edges.
    power = light * pen.alpha
    if power < 0.002:
        return
    pen.flush()
    pen.frame.world(
        name,
        pen.view,
        lambda w: w.line(a, b, width, opacity=power),
        depth=False,
        reference_scale=70,
        width_bounds=(0.18, 4.5),
    )


def compose(pen: Pen, t: float) -> None:
    """Draw the sight-line pillars, then their bright suspended strokes.

    The pillars use the city camera. The suspended strokes use the signature camera.
    """
    camera, final = film_pose(vantage(t)), film_pose(vantage(155540))
    u = ease(153056, 155420, t)
    release = ease(154970, 155540, t)
    if release < 1:
        pen.flush()
        view = replace(camera, near=0.32)

        def pillars(batch: WorldBatch) -> None:
            _pillars(CityPen(pen.frame, view, pen.alpha, batch), final, t, u, release)

        pen.frame.world(
            "maker/pillars", view, pillars, reference_scale=70, width_bounds=(0.18, 4.5)
        )

    for i, (ax, ay, bx, by) in enumerate(_LETTERS):
        depth = 33 + 76 * noise(197 * i + 5)
        a = _fold(_along(final, _glyph(ax, ay), depth), camera, 0.1)
        b = _fold(_along(final, _glyph(bx, by), depth), camera, 0.1)
        width = depth * (0.012 + 0.0775 * u)
        name = f"maker/cap/{i}"
        _cap(pen, name, a, b, width, 0.95 * u)
        pen.point(name + "/start", a, width * 0.5, u)
        pen.point(name + "/end", b, width * 0.5, u)


def _letters(pen: Pen, t: float, local: float) -> None:
    for i, (ax, ay, bx, by) in enumerate(_LETTERS):
        fraction = i / len(_LETTERS)
        progress = ease(fraction * 425, 1260 + fraction * 425, local) * ease(
            6190 + fraction * 430, 5020 + fraction * 430, local
        )
        angle = fraction * tau + 0.00024 * local

        ends: list[Point3] = []
        for k, (x, y) in enumerate(((ax, ay), (bx, by))):
            phase = angle + (1.24 if local < 3500 else -1.65) * k
            edge = (
                (5.83 - 0.76 * k) * cos(phase),
                (4.92 - 0.93 * k) * sin(phase),
                2.35 * sin(2 * phase),
            )
            ends.append(mix(edge, _glyph(x, y), progress))

        a, b = ends
        width = 1.55 + 7.4 * progress
        takeoff = 150050 + fraction * 1630
        light = ease(takeoff - 370, takeoff + 550, t)
        name = f"maker/letter/{i}"
        _cap(pen, name, a, b, width, 0.95 * light)
        pen.point(name + "/start", a, width / 2, light)
        pen.point(name + "/end", b, width / 2, light)


def _rings(pen: Pen, local: float) -> None:
    hold = ease(0, 1570, local) * ease(6746, 5190, local)
    for k in range(3):
        radius = (5.75 + k * 0.36) * (1 + 0.1 * hold)
        spin = 0.00018 * local + k * 0.09
        u = roll((radius, 0, 0), spin)
        v = roll(pitch((0, radius, 0), 0.81 - 0.58 * hold), spin)
        opacity = (0.52 - k * 0.12) * ease(0, 625, local)
        previous = u
        for j in range(1, 13):
            angle = tau * j / 12
            point = add(scale(u, cos(angle)), v, sin(angle))
            pen.line(f"maker/ring/{k}/{j}", previous, point, 2.0, opacity)
            previous = point


def maker(
    frame: PathFrame,
    t: float,
    alpha: float,
    *,
    uhd: bool = False,
) -> None:
    """Draw the maker credit at song time t in milliseconds with the caller's shot alpha.

    The authored window is 147314 to 160823 ms. The wall batch covers the
    sight-line pillars. The mask is drawn between the letters and rings.
    """
    local = t - 154077
    pen = Pen(frame, Camera(eye=(0, 0, -_SIGNATURE_DEPTH), focal=_FOCAL), DUALITY, alpha)
    _vault(pen, t, "maker/vault")
    if t < 155920:
        _kerbs(pen, t)
    if t < 155845:
        compose(pen, t)
    else:
        _letters(pen, t, local)
    if 153056 <= t < 154642:
        pen.flush()
        reflection = Pen(frame, pen.view, pen.score, alpha * 0.73)
        _vault(reflection, t, "maker/reflection")
        reflection.flush()
    if local >= 0:
        weight = ease(1090, 1780, local) * ease(5260, 4750, local) * alpha
        if weight > 0:
            pen.flush()
            frame.stamp(
                "maker/signature",
                _mask_pixels(uhd),
                density=3 if uhd else 1,
                left=0,
                top=_MASK_TOP,
                width=_MASK_WIDTH,
                height=_MASK_HEIGHT,
                opacity=weight,
            )
        _rings(pen, local)
    pen.flush()
