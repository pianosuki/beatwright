"""Stars, dust, and the water lights for the choir's sprite layers."""

from __future__ import annotations

from math import cos, exp, hypot, pi, sin, sqrt, tau
from typing import TYPE_CHECKING

from film.basin import CROWN, LAMP, NAVE_RADIUS, WATER, mirror, slow
from film.brush import noise
from film.lamp import (
    _ARRIVALS,
    _HOME,
    _SKY,
    LAST_TONE,
    _star_path,
    _star_travel,
    _through_oculus,
    last_pan,
)
from film.sanctuary import _fog
from film.space import add, dot, ease, mix, scale, xz
from film.stone import OCULUS_RADIUS

from .project import screen, view, weight

if TYPE_CHECKING:
    from film.space import Point3

    from .project import Plot


def _water_hit(eye: Point3, virtual_light: Point3) -> Point3:
    return mix(eye, virtual_light, (eye[1] - WATER) / (eye[1] - virtual_light[1]))


def water_margin(eye: Point3, at: Point3) -> float:
    """Measure the distance from a reflected ray's surface hit to the pool rim."""
    x, _, z = _water_hit(eye, at)
    return NAVE_RADIUS - hypot(x, z)


def _glow(p: Plot, feature: int, at: Point3, radius: float, opacity: float) -> None:
    if p.alpha * opacity < 0.004:
        return
    q = view(p.cam, at)
    if q[2] >= 0.16:
        x, y, z = screen(p.cam, q)
        size = 2 * radius * weight(p.cam.focal, z)
        p.screen(feature, "qglow", x, y, size, size, 0.0, opacity)


def _direct_star(p: Plot, feature: int, at: Point3, radius: float, opacity: float) -> None:
    if p.alpha * opacity >= 0.004 and _through_oculus(p.cam.eye, at):
        p.star(feature, at, 1.29 * radius, opacity)


def _reflected_star(p: Plot, feature: int, at: Point3, radius: float, opacity: float) -> None:
    eye = p.cam.eye
    if p.alpha * opacity < 0.004 or not _through_oculus(mirror(eye), at):
        return
    reflected = mirror(at)
    fade = ease(0.0, 0.14, water_margin(eye, reflected))
    if fade > 0:
        p.star(feature, reflected, radius, opacity * fade)


def figures(p: Plot, t: int, coda: bool, turn: float, lamp_power: float) -> None:
    """Paint four settled stars, the traveling star and trail, and the pendant."""
    for j, (sky, arrive) in enumerate(zip(_SKY, _ARRIVALS, strict=True)):
        settle = slow(arrive - 2050, arrive, t) if coda else 1.0
        at = add(sky, (-3.6 if j < 2 else 3.6, 0, -2.7 if j % 2 else 2.7), 1 - settle)
        glint = 0.92 + 0.08 * sin(t * 0.00052 + j * 1.33)
        _direct_star(
            p, 8000 + j, at, 5.95 if j % 2 else 5.3, (0.64 + 0.09 * (j % 2)) * glint * settle
        )
        if coda:
            _reflected_star(p, 8010 + j, at, 4.35, 0.075 * turn * settle)

    u = _star_travel(t, coda)
    if u > 0:
        at = _star_path(u)
        size = 8.7 * min(1.0, max(0.0, (at[1] - 6.0) / 27.0)) ** 0.62 + 2.7
        moving = sin(pi * u)
        handoff = ease(0.0, 0.013, u)
        _direct_star(p, 8020, at, size, 0.96 * handoff)
        if _through_oculus(p.cam.eye, at):
            _glow(p, 8021, at, 2.35 * size, 0.23 * handoff)
        if moving > 0.035:
            for k in range(1, 13):
                age = k * (38 if coda else 105)
                trail = _star_path(_star_travel(t - age, coda))
                fade = 1 - k / 13
                if _through_oculus(p.cam.eye, trail):
                    p.dot(8030 + k, trail, 1.25 * fade, 0.60 * fade * moving)
    _direct_star(p, 8050, LAMP, 2.58, 0.98 * lamp_power)
    _glow(p, 8051, LAMP, 37.0, 0.44 * lamp_power)
    _glow(p, 8052, LAMP, 76.0, 0.12 * lamp_power)


def _surface_glints(
    p: Plot, phase: float, hit: Point3, shine: float, turn: float, polish: float
) -> None:
    for j in range(36):
        u, v = noise(1723 * j + 52), noise(946 * j + 63)
        a = tau * v + 0.26 * sin(phase * 0.49 + u * 7)
        reach = (0.13 + 1.67 * u) * (0.91 + 0.1 * sin(phase * 1.65 + j))
        glint = sin(j + phase * 2.3)
        lit = shine * turn * (1 - u) ** 1.55 * (0.52 + 0.48 * (glint * glint))
        center = add(hit, xz(reach, a, 0.004))
        arm = xz(0.027 + 0.112 * u, a + pi / 2)
        if hypot(center[0], center[2]) < NAVE_RADIUS - sqrt(dot(arm, arm)):
            p.line(
                8120 + j,
                add(center, arm, -1),
                add(center, arm),
                1.5 + (1.18 - 1.5) * polish,
                lit * 0.6,
            )


def _last_ring(p: Plot, t: int, hit: Point3, tone: float) -> None:
    u = slow(LAST_TONE, LAST_TONE + 3800, t)
    radius = 0.10 + 3.30 * u
    gain = tone * 0.34 * (1 - u)
    if gain <= 0.003:
        return
    right = (p.cam.right[0], 0.0, p.cam.right[2])
    right = scale(right, 1 / max(1e-12, sqrt(dot(right, right))))
    balance = 0.63 * last_pan(t)
    center = add(hit, (0, 0.007, 0))
    for j in range(24):
        a, b = j * tau / 24, (j + 1) * tau / 24
        side = dot(right, xz(1, (a + b) * 0.5))
        start, end = add(center, xz(radius, a)), add(center, xz(radius, b))
        if hypot(start[0], start[2]) < NAVE_RADIUS and hypot(end[0], end[2]) < NAVE_RADIUS:
            p.line(8170 + j, start, end, 1.52, gain * (1 + balance * side))


def pool_sprites(
    p: Plot,
    t: int,
    coda: bool,
    turn: float,
    lamp_power: float,
    tone: float,
    polish: float,
    carried: bool,
) -> None:
    """Paint the nave ripples and the light intercepted by the water."""
    if turn < 0.004:
        return
    phase = t * 0.001
    if not carried:
        for j in range(8):
            radius = 0.47 + j * 0.57 + 0.08 * sin(0.89 * phase + j * 0.8)
            gain = (0.058 + 0.042 * lamp_power) * turn * (1 + (0.79 - 1) * polish)
            p.ring(8100 + j, (0, WATER, 0), (radius, 0, 0), (0, 0, radius), gain)
    source = _HOME if coda else LAMP
    hit = _water_hit(p.cam.eye, mirror(source))
    shine = tone if coda else lamp_power
    if shine < 0.003 or hypot(hit[0], hit[2]) > NAVE_RADIUS:
        return
    if not carried:
        flash = slow(LAST_TONE - 145, LAST_TONE + 185, t) if coda else shine
        _reflected_star(
            p, 8110, source, 14.4 if coda else 2.75, (0.96 * flash if coda else 0.85 * shine) * turn
        )
    if coda:
        fill = slow(LAST_TONE - 95, LAST_TONE + 990, t)
        _glow(
            p,
            8111,
            add(mirror(LAMP), p.cam.vertical, -0.48 * (1 - fill)),
            27.0,
            0.42 * shine * turn,
        )
    else:
        _glow(p, 8111, mirror(LAMP), 22.0, (0.24 + (0.16 - 0.24) * polish) * shine * turn)
    _surface_glints(p, phase, hit, shine, turn, polish)
    if coda:
        _last_ring(p, t, hit, tone)


def atmosphere(p: Plot, t: int, exposure: float, lamp_power: float) -> None:
    """Paint the drifting dust and the glow around the oculus."""
    phase = t * 0.001
    for i in range(48):
        a, r = tau * noise(227 * i + 12), 1.35 + 12.6 * noise(309 * i + 6)
        ph, y = noise(417 * i + 920) * tau, 0.42 + 18.6 * noise(615 * i + 35)
        at = add(
            xz(r, a, y),
            (
                0.41 * sin(phase * 0.105 + ph),
                0.36 * sin(phase * 0.162 + ph),
                0.39 * cos(phase * 0.09 + ph),
            ),
        )
        if at[1] > 13.25 and r > 6.5:
            continue
        glint = 0.68 + 0.32 * sin(phase * 0.65 + ph)
        offset = add(at, LAMP, -1)
        lamp_near = exp(-0.2 * dot(offset, offset))
        value = exposure * glint * _fog(view(p.cam, at)[2]) * (0.23 + 0.55 * lamp_near * lamp_power)
        p.dot(8300 + i, at, 0.68 + 0.44 * noise(211 * i + 54), value)
    for j in range(4):
        _glow(
            p,
            8400 + j,
            xz(OCULUS_RADIUS + 0.40, (j + 0.66) * tau / 4, CROWN - 0.33),
            114.0,
            0.035 * exposure,
        )
