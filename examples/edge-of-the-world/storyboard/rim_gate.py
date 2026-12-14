"""Place the stair, etched glass and the two waves of the portal iris."""

from __future__ import annotations

from dataclasses import replace
from itertools import pairwise
from math import cos, pi, sin, tau
from typing import TYPE_CHECKING

from film.brush import noise
from film.gate import (
    _CROSSING_ORDER,
    _CROSSING_TIMES,
    _LONG_NOTES,
    _NORMAL,
    _OUTREACH,
    _PERIMETER_ORDER,
    _RIGHT,
    _UP,
    DUALITY,
    GATE_CENTRE,
    _arc,
    _clamp,
    _flash,
    _inlay,
    _rose_tip,
    anchor,
    bevel,
)
from film.space import add, cross, ease, mix, pitch, scale, xz, yaw

from .project import screen, view, weight
from .rim_camera import edge_view
from .rim_disk import ORIGIN, RADIUS, norm

if TYPE_CHECKING:
    from film.gate import Etching

    from .project import Plot


def _stairs(p: Plot, t: int, s: float, rise: float, turn: float) -> None:
    for k in range(22):
        v = ease(0, 1, (rise - k * 0.025) / 0.48)
        a = (-1.04, v * ((k - 10) * 0.12) - 0.12 - (1 - v) * 2, 8 + 0.54 * k)
        r = (2.08, 0.0, 0.0)
        d = (0.0, 0.0, 0.63 if k == 21 else 0.50)
        beat = _flash(t - (232627 + int(k * 1.5) * 234.375), 290)
        ink = (0.62 + 0.22 * cos(k * 0.8 - s * 3.35) + 0.25 * beat) * v * (1 - 0.78 * turn)
        base = 28000 + k * 10
        b = add(a, r)
        p.line(base, a, b, 2.13, ink)
        p.line(base + 1, a, add(a, d), 1.95, ink)
        p.line(base + 2, b, add(b, d), 1.95, ink)
        p.line(base + 3, add(a, d), add(b, d), 1.60, ink * 0.79)
        lower = (0.0, -0.1, 0.0)
        p.line(base + 4, add(a, lower), add(b, lower), 1.25, ink * 0.65)


def _answer(p: Plot, t: int) -> None:
    pickup = DUALITY.pickup
    finish = t - pickup[-1][0]
    if t < pickup[0][0] or finish >= 765:
        return
    p = replace(p, alpha=p.alpha * (ease(765, 154, finish) * 0.71))
    size = 1.31
    right, up = scale(_RIGHT, 1.1), scale(_UP, 1.1)
    tips = tuple(add(add(GATE_CENTRE, right, q.real), up, q.imag) for _, q in pickup)
    star = 32000
    p.star(star, tips[0], size * 3.98, _flash(t - pickup[0][0], 217))
    star += 1
    for i in range(1, 6):
        at, next_at = pickup[i][0], pickup[i + 1][0]
        age = t - at
        if age < 0:
            break
        u = _clamp(age / (next_at - at))
        a, b = tips[i : i + 2]
        head = mix(a, b, 0.74 * u + 0.26 * ease(0, 1, u))
        base = 30000 + 2 * (i - 1)
        flashback = 0.73 + 0.27 * _flash(age, 260) + 0.22 * _flash(finish, 110)
        p.line(base, a, head, 1.48 * size, flashback)
        p.line(base + 1, mix(a, head, 0.77), head, 2.08 * size, 0.66 * (1 - u))
        p.star(star, a, size * 3.18, 0.48 + 0.52 * _flash(age, 184))
        star += 1
        if u < 1:
            p.star(star, head, 3.48 * size, 1.0)
            star += 1
    if finish >= 0:
        p.star(star, tips[-1], size * 4.26, _flash(finish, 180))


def _hands(p: Plot, t: int) -> None:
    line, star, dot = 40000, 42000, 44000
    for row in DUALITY.copper:
        age = t - row[0].time
        finish = t - row[-1].time - row[-1].duration
        if age < -469 or finish > 1380:
            continue
        tips = tuple(_inlay(note.tip * 0.675, -0.04) for note in row)
        trace = ease(1380, 250, finish) * ease(246024, 245604, t)
        if age < 0:
            p.dot(dot, tips[0], 2.46, ease(-469, 0, age) * 0.55)
            dot += 1
        for j, note in enumerate(row):
            elapsed = t - note.time
            if elapsed < 0:
                break
            u = _clamp(elapsed / note.duration)
            a, b = tips[j], tips[(j + 1) % 5]
            head = mix(a, b, u * 0.8 + ease(0, 1, u) * 0.2)
            fire = _flash(elapsed, 285)
            p.line(line, a, head, 1.74, trace * (0.73 + 0.21 * fire + 0.23 * _flash(finish, 162)))
            p.star(star, a, 3.34, trace * (0.40 + 0.6 * fire))
            p.dot(dot, head, 2.06, trace * _flash(elapsed, 340))
            line += 1
            star += 1
            dot += 1


def _cut_glass(p: Plot, base: int, section: Etching, t: int, light: float) -> None:
    age = t - section.time
    if age < 0:
        return
    joints = tuple(_inlay(point, -0.053) for point in section.joints)
    runs = tuple((a, b, norm(add(b, a, -1))) for a, b in pairwise(joints))
    reach = sum((run for _, _, run in runs), 0.0) * _clamp(age / section.duration)
    head = joints[0]
    for j, (a, b, run) in enumerate(runs):
        if reach <= 0:
            break
        head = mix(a, b, _clamp(reach / run))
        normal = cross(add(b, a, -1), _NORMAL)
        edge = scale(scale(normal, 1 / norm(normal)), 0.038)
        line = base + 3 * j
        p.line(line, a, head, 4.25, light)
        for k, sign in enumerate((-1, 1), 1):
            p.line(line + k, add(a, edge, sign), add(head, edge, sign), 1.13, light * 0.74)
        p.dot(base + 4000 + j, a, 2.32, light)
        reach -= run
    p.star(base + 2000, joints[0], 3.2, 0.88 * light)
    p.star(base + 2001, head, 4.5, light * _flash(age, 415))


def _fissure(p: Plot, t: int, strength: float) -> None:
    life = ease(246455, 247627, t)
    beat = _flash(t - 247627, 460)
    exposed = ease(247392, 248654, t)
    for i in range(12):
        section, joint = _rose_tip(i, DUALITY)
        age = t - (section.time + joint * 58.59)
        if age < 0:
            continue
        base = 85000 + i * 100
        a = bevel(i)
        if i % 2 == 0:
            radial = add(a, GATE_CENTRE, -1)
            perp = cross(radial, _NORMAL)
            perp = scale(perp, 1 / norm(perp))
            for h in range(3):
                length = 0.12 + 0.37 * noise(i * 67 + h * 5)
                direction = scale(add(radial, scale(perp, h - 1), 1.1), length)
                grow = ease(0, 695, age - 37 * h)
                v = a
                for j in range(1, 9):
                    u = min(j / 8, grow)
                    w = add(a, scale(direction, u), 0.66 + 0.32 * life + 0.16 * beat)
                    wobble = scale(perp, noise(59 * i + 29 * j + h) - 0.5)
                    w = add(w, scale(wobble, 0.16), sin(pi * u))
                    ink = strength * (0.2 + 0.63 * life) * (1 - 0.75 * u)
                    width = (1.03 if h else 1.87) * (1 - 0.59 * u)
                    p.line(base + 10 * h + j, v, w, 1.23 * width, 1.14 * ink)
                    v = w
                    if u < j / 8:
                        break
        if not exposed:
            continue
        for j in range(1, 5):
            width, depth = 1 + 0.045 * j * (1 + 0.12 * beat), j * 0.087
            c, d = bevel(i, width, depth), bevel((i + 1) % 12, width, depth)
            ink = strength * exposed * (0.69 - 0.11 * j)
            p.line(base + 40 + j, c, d, 1.23 * 1.24, 1.14 * ink)
            if j == 4:
                p.line(base + 50, a, c, 1.23 * 1.65, 1.14 * (strength * exposed * 0.77))
        p.dot(base + 60, a, 3.1 + 1.8 * beat, strength * exposed)
        v = view(p.cam, a)
        if v[2] >= 0.16:
            x, y, z = screen(p.cam, v)
            size = 54 * weight(p.cam.focal, z)
            p.screen(base + 61, "mist", x, y, size, size, 0, 0.42 * (strength * exposed))


def _opening(p: Plot, t: int) -> None:
    p = replace(p, alpha=1.0)
    centre = view(p.cam, _inlay(0j, -0.05))
    if centre[2] < 0.45:
        return
    centre = screen(p.cam, centre)
    for wave, (start, end) in enumerate(((247551, 248816), (249502, 250924))):
        width = ease(start, end, t)
        if width <= 0:
            break
        rim = tuple(view(p.cam, bevel(i, width, -0.05)) for i in range(12))
        for i, a in enumerate(rim):
            b = rim[(i + 1) % 12]
            if min(a[2], b[2]) > 0.18:
                p.triangle(
                    93000 + wave * 100 + i * 2, centre, screen(p.cam, a), screen(p.cam, b), 1
                )
    show = ease(247730, 248840, t) * ease(250125, 249610, t)
    if show <= 0.001:
        return

    # Keep the far world's angular size as the iris moves into alignment.
    back = edge_view(t)
    q = screen(back, view(back, ORIGIN))
    u = ease(247730, 248540, t)
    x, y, _ = mix(centre, q, u)
    angle = 0.12 * sin(pi * ease(247627, 257002, t)) * u
    w = 2 * RADIUS * back.focal / q[2] * u
    h = w * abs(back.forward[1])
    p.screen(93200, "ring", x, y, w / 0.96, h / 0.96, angle, 0.95 * show)
    p.screen(93201, "disk", x, y, w, h, angle, 0.96 * show)
    trail = ease(248510, 249450, t)
    c, s = cos(angle), sin(angle)
    for j in range(34):
        azimuth = tau * j / 34
        dx, dy = cos(azimuth) * w * 0.5, sin(azimuth) * h * 0.5
        length = (0.05 + 0.24 * noise(8 + j)) * w * trail
        p.screen(
            93210 + j,
            "sbar",
            x + dx * c - dy * s,
            y + dx * s + dy * c + length * 0.5,
            length,
            1.3,
            pi / 2,
            show * (0.2 + 0.38 * noise(j + 15)),
        )


def _send(p: Plot, t: int) -> None:
    for i, (a, b, reach, spoke) in enumerate(
        zip(_LONG_NOTES[::2], _LONG_NOTES[1::2], _OUTREACH, _PERIMETER_ORDER, strict=True)
    ):
        if t < a:
            break
        v = 0.5 * (ease(a, b, t) + ease(b, b + 1875, t))
        radius = reach / _OUTREACH[0]
        source = anchor(spoke)
        direction = pi * 0.5 - tau * spoke / 5
        target = xz(15 + 6 * radius, direction, 11 + 9 * radius)
        base = 82000 + i * 100
        fade = ease(7100, 3100, t - a)
        opacity = 0.91 * fade
        if opacity * p.alpha >= 0.016:
            start = _arc(source, target, radius, direction, 0)
            for k in range(28):
                end = _arc(source, target, radius, direction, v * (k + 1) / 28)
                p.line(base + k, start, end, 4.7, opacity)
                start = end
        p.star(
            base + 50,
            _arc(source, target, radius, direction, v),
            8 + 4 * _flash(t - b, 600),
            ease(19000, 3800, t - a),
        )
        p.star(base + 51, source, 5, _flash(t - a, 650))


def gate(p: Plot, t: int, rise: float, turn: float, signal: float, *, outer: bool) -> None:
    """Paint the stairs, window and musical figures in their original layer order."""
    if t < 225127:
        return
    s = (t - 232627) * 0.001
    _stairs(p, t, s, rise, turn)
    opened = ease(232627, 241502, t)
    carve = ease(245255, 245752, t)
    hold = ease(232920, 236627, t) * ease(249502, 247627, t)
    p.star(
        29000,
        mix((0, 1.66, 18.84), GATE_CENTRE, ease(232627, 241002, t)),
        (4.35 + signal * 1.9) * (1 - 0.54 * carve) + _flash(t - 246923, 140) * 3,
        hold,
    )
    for k, note in enumerate((238252, 238603, 238955)):
        a = s * 0.16 + k * tau / 3
        fold = (1 - carve) * (0.45 + 0.34 * k) * sin(a)
        p.ring(
            29010 + k,
            GATE_CENTRE,
            yaw(scale(_RIGHT, 0.99), fold),
            pitch(scale(_UP, 0.99), 0.56 * cos(a) * (1 - carve)),
            opened * 0.52 * (1 - 0.90 * carve),
        )
        a, b = k * tau / 3, (k + 1) * tau / 3
        p.line(
            29020 + k,
            add(add(GATE_CENTRE, _RIGHT, cos(a)), _UP, sin(a)),
            add(add(GATE_CENTRE, _RIGHT, cos(b)), _UP, sin(b)),
            2.15,
            0.75 * _flash(t - note, 380),
        )
    _answer(p, t)
    _hands(p, t)
    for i, section in enumerate(DUALITY.rose):
        _cut_glass(p, 50000 + i * 10000, section, t, 0.98 - 0.19 * turn)
    if not outer:
        if t >= 245752:
            _fissure(p, t, 1 - ease(247850, 250780, t) * 0.68)
        if t >= 247551:
            _opening(p, t)
    for k, (at, n) in enumerate(zip(_CROSSING_TIMES, _CROSSING_ORDER, strict=True)):
        age = t - at
        if age < 0:
            break
        start, end = anchor(n), anchor(_CROSSING_ORDER[(k + 1) % 5])
        p.line(80000 + k, start, mix(start, end, ease(0, 110, age)), 2.61, 1 - 0.23 * turn)
        p.star(80010 + k, start, 2.2 + 2.8 * _flash(age, 700), 0.28 + 0.72 * _flash(age, 700))
    _send(p, t)
