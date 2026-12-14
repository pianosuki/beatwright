"""World-space stars, haze and water light in the basilica.

Times are song milliseconds. Pass the sanctuary's envelopes and a Pen with
the chosen nave camera. At the join, use `basin.join_at(t).nave` while the
join is active, fade water visibility with `1 - join.silver()`, and pass
`join.carrying()` to waterwork. Flush queued water strokes before changing
`Pen.alpha` for dust and lights.
"""

from __future__ import annotations

from functools import cache
from math import cos, exp, hypot, pi, sin, tau
from typing import TYPE_CHECKING

from . import basin
from .brush import noise
from .space import add, dot, ease, mix, scale, xz
from .stone import OCULUS_RADIUS

if TYPE_CHECKING:
    from geomotif.spatial import Point3

    from .brush import Pen

LAST_TONE = 307627
_RELEASE = 300127
_SEPARATION, _CATCH, _LIFT = 15127, 33877, 294150
_ARRIVALS = (289850, 291550, 293350, 294850)

# At the resting camera, the central star and pendant share a reflected ray.
_SKY_HEIGHT = 35.0
_SIGHTLINE = (basin.LAST_EYE[1] + _SKY_HEIGHT - 2 * basin.WATER) / (
    basin.LAST_EYE[1] + basin.LAMP[1] - 2 * basin.WATER
)
_HOME = (basin.LAST_EYE[0] * (1 - _SIGHTLINE), _SKY_HEIGHT, basin.LAST_EYE[2] * (1 - _SIGHTLINE))
_SKY = tuple(
    add(_HOME, (x, 0.0, z)) for x, z in ((-2.64, -0.47), (-1.80, -1.31), (1.76, 1.16), (2.60, 0.37))
)


def _through_oculus(eye: Point3, star: Point3) -> bool:
    if star[1] < basin.CROWN - 0.16:
        return True
    if star[1] == eye[1]:
        return False
    x, _, z = mix(eye, star, (basin.CROWN + 0.45 - eye[1]) / (star[1] - eye[1]))
    return x * x + z * z < OCULUS_RADIUS * OCULUS_RADIUS


def _star_path(u: float) -> Point3:
    near, far = (2.7, 8.0, 1.0), (-3.1, 24.6, 0.15)
    a = mix(basin.LAMP, near, u)
    b = mix(near, far, u)
    c = mix(far, _HOME, u)
    arc = mix(mix(a, b, u), mix(b, c, u), u)
    return add(arc, (0.89 * sin(tau * u), 0.0, 0.77 * sin(1.6 * pi * u)), sin(pi * u))


def _star_travel(t: float, coda: bool) -> float:
    if coda:
        return basin.slow(_LIFT, _RELEASE, t)
    return 1 - basin.slow(_SEPARATION, _CATCH, t)


def _reflected_star(p: Pen, name: str, at: Point3, radius: float, opacity: float) -> None:
    eye = p.view.eye
    if opacity < 0.004 or not _through_oculus(basin.mirror(eye), at):
        return
    x, y, z = basin.mirror(at)
    # The degenerate case of the water cone for a single reflected point.
    height, depth = eye[1] - basin.WATER, basin.WATER - y
    hit_x, hit_z = height * x + depth * eye[0], height * z + depth * eye[2]
    limit = basin.NAVE_RADIUS * (height + depth)
    if hit_x * hit_x + hit_z * hit_z <= limit * limit:
        p.star(name, (x, y, z), radius, opacity)


def lights(p: Pen, t: float, *, coda: bool, turn: float, lamp_power: float) -> None:
    """Paint the four sky stars, the traveling star and trail, and the pendant light."""
    eye = p.view.eye
    for j, (sky, arrival) in enumerate(zip(_SKY, _ARRIVALS, strict=True)):
        settle = basin.slow(arrival - 2050, arrival, t) if coda else 1.0
        direction = -3.6 if j < 2 else 3.6
        at = add(sky, (direction, 0.0, -2.7 if j % 2 else 2.7), 1 - settle)
        glint = 0.92 + 0.08 * sin(t * 0.00052 + j * 1.33)
        opacity = (0.64 + 0.09 * (j % 2)) * glint * settle
        name = f"basilica/sky/{j}"
        if opacity > 0 and _through_oculus(eye, at):
            p.star(name, at, 5.95 if j % 2 else 5.3, opacity)
        if coda:
            _reflected_star(p, name + "/reflection", at, 4.35, 0.075 * turn * settle)

    travel = _star_travel(t, coda)
    if travel > 0:
        at = _star_path(travel)
        height = min(1.0, max(0.0, (at[1] - 6.0) / 27.0))
        if _through_oculus(eye, at):
            p.star("basilica/borrowed", at, 8.7 * height**0.62 + 2.7, 0.96)
        moving = sin(pi * travel)
        if moving > 0.035:
            lag = 38.0 if coda else 105.0
            for k in range(1, 13):
                trail = _star_path(_star_travel(t - k * lag, coda))
                if _through_oculus(eye, trail):
                    fade = 1 - k / 13
                    p.point(
                        f"basilica/trail/{k}", trail, 1.25 * fade, 0.60 * fade * moving, 5.4 * fade
                    )

    if lamp_power > 0.004:
        p.star("basilica/pendant/star", basin.LAMP, 2.58, 0.98 * lamp_power)
        p.point("basilica/pendant/core", basin.LAMP, 1.2, 0.84 * lamp_power, 37.0)


@cache
def _dust_seeds() -> tuple[tuple[Point3, float, float, float], ...]:
    seeds = []
    for i in range(118):
        angle = tau * noise(227 * i + 12)
        radius = 1.35 + 12.6 * noise(309 * i + 6)
        phase = noise(417 * i + 920) * tau
        height = 0.42 + 18.6 * noise(615 * i + 35)
        size = 0.68 + 0.44 * noise(211 * i + 54)
        seeds.append((xz(radius, angle, height), radius, phase, size))
    return tuple(seeds)


def dust(p: Pen, t: float, *, lamp_power: float, visibility: float) -> None:
    """Move the seeded dust through the nave. Light it near the lamp."""
    tm = t * 0.001
    eye, forward = p.view.eye, p.view.forward
    for i, (center, radius, phase, size) in enumerate(_dust_seeds()):
        at = add(
            center,
            (
                0.41 * sin(tm * 0.105 + phase),
                0.36 * sin(tm * 0.162 + phase),
                0.39 * cos(tm * 0.09 + phase),
            ),
        )
        if at[1] > 13.25 and radius > 6.5:
            continue
        depth = max(0.0, dot(add(at, eye, -1), forward) - 3)
        fog = 0.19 + 0.81 * exp(-0.00105 * depth * depth)
        glint = 0.68 + 0.32 * sin(tm * 0.65 + phase)
        delta = add(at, basin.LAMP, -1)
        near_lamp = exp(-0.2 * dot(delta, delta))
        opacity = visibility * glint * fog * (0.23 + 0.55 * near_lamp * lamp_power)
        p.point(f"basilica/dust/{i}", at, size, opacity, 8.2 if i % 19 == 0 else 0.0)


def halation(p: Pen, *, visibility: float, lamp_power: float) -> None:
    """Lay the oculus, transept and pendant halos behind the stonework."""
    for j in range(4):
        angle = (j + 0.66) * tau / 4
        at = xz(OCULUS_RADIUS + 0.40, angle, basin.CROWN - 0.33)
        p.point(f"basilica/halation/oculus/{j}", at, 0.08, 0.082 * visibility, 114.0)
    for j, x in enumerate((-4.8, 4.8)):
        p.point(f"basilica/halation/transept/{j}", (x, 7.8, 14.4), 0.06, 0.075 * visibility, 170.0)
    p.point("basilica/halation/pendant", basin.LAMP, 0.08, 0.16 * lamp_power, 76.0)


def last_pan(t: float) -> float:
    """Give the final note's stereo pan from the film's fit near 1.4 kHz, positive right."""
    return -0.79 + (0.83 + 0.79) * ease(308075, 310680, t)


def _nave_ripples(p: Pen, t: float, tm: float, visible: float, lamp_power: float) -> None:
    opacity = (0.046 + 0.037 * lamp_power) * visible
    # Consecutive edges keep the original ring phase and paint order.
    edges = 64
    for j in range(basin.NAVE_RIPPLES):
        radius = basin.nave_ripple(t, j)
        phase = 0.26 * j + sin(tm * 0.22 + j) * 0.31
        points = tuple(xz(radius, phase + tau * k / edges, basin.WATER) for k in range(edges + 1))
        p.path(f"basilica/water/ripple/{j}", points, basin.NAVE_RIPPLE_WIDTH, opacity)


def _surface_glints(p: Pen, hit: Point3, tm: float, light: float) -> None:
    for j in range(50):
        u, v = noise(1723 * j + 52), noise(946 * j + 63)
        angle = tau * v + 0.26 * sin(tm * 0.49 + u * 7)
        reach = (0.13 + 1.67 * u) * (0.91 + 0.1 * sin(tm * 1.65 + j))
        center = add(hit, xz(reach, angle, 0.004))
        if center[0] * center[0] + center[2] * center[2] > basin.NAVE_RADIUS**2:
            continue
        glint = sin(j + tm * 2.3)
        opacity = light * (1 - u) ** 1.55 * (0.52 + 0.48 * glint * glint)
        delta = xz(0.027 + 0.112 * u, angle + pi / 2)
        p.line(
            f"basilica/water/glint/{j}",
            add(center, delta, -1),
            add(center, delta),
            0.9,
            opacity * 0.5,
        )


def _last_ring(p: Pen, t: float, hit: Point3, tone: float, stereo: bool) -> None:
    progress = basin.slow(LAST_TONE, LAST_TONE + 3800, t)
    radius = 0.10 + 3.30 * progress
    opacity = tone * 0.34 * (1 - progress)
    if opacity <= 0.003:
        return
    edges = 74
    points = tuple(add(hit, xz(radius, tau * (j / edges), 0.007)) for j in range(edges + 1))
    name = "basilica/water/last-ring"
    if stereo:
        # Orient the intensity along screen right without shifting the star.
        x, _, z = p.view.right
        right = scale((x, 0.0, z), 1 / max(1e-12, hypot(x, z)))
        balance = 0.63 * last_pan(t)
        levels = tuple(
            opacity * (1 + balance * dot(right, xz(1.0, tau * (j + 0.5) / edges)))
            for j in range(edges)
        )
        p.path(name, points, 0.96, levels)
    else:
        p.path(name, points, 0.96, opacity)


def waterwork(
    p: Pen,
    t: float,
    *,
    coda: bool,
    visible: float,
    lamp_power: float,
    tone: float,
    stereo: bool,
    carried: bool = False,
) -> None:
    """Paint pool ripples, reflected light and the final note's expanding ring.

    A carried basin leaves the eight flat ripples and central reflection to
    the inlet. The caller supplies the join's fade in `visible`.
    """
    if visible < 0.004:
        return
    tm = t * 0.001
    if not carried:
        _nave_ripples(p, t, tm, visible, lamp_power)

    source = _HOME if coda else basin.LAMP
    shine = tone if coda else lamp_power
    eye = p.view.eye
    virtual = basin.mirror(source)
    if shine < 0.003 or eye[1] == virtual[1]:
        return
    hit = mix(eye, virtual, (eye[1] - basin.WATER) / (eye[1] - virtual[1]))
    if hypot(hit[0], hit[2]) > basin.NAVE_RADIUS:
        return

    if not carried:
        if coda:
            flash = basin.slow(LAST_TONE - 145, LAST_TONE + 185, t)
            size, opacity = 14.4, 0.96 * flash
        else:
            size, opacity = basin.REFLECTION_SIZE, basin.REFLECTION_OPACITY * shine
        _reflected_star(p, "basilica/water/reflected-star", source, size, opacity * visible)
    if coda:
        fill = basin.slow(LAST_TONE - 95, LAST_TONE + 990, t)
        below = add(basin.mirror(basin.LAMP), p.view.vertical, -0.48 * (1 - fill))
        p.point("basilica/water/lamp-fill", below, 0.10, 0.42 * shine * visible, 27.0)

    _surface_glints(p, hit, tm, shine * visible)
    if coda:
        _last_ring(p, t, hit, tone, stereo)
