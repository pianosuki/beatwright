"""Draw the two launches, the resonator chamber and its spiral walk."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import replace
from math import ceil, cos, exp, fmod, pi, sin, sqrt, tau
from typing import TYPE_CHECKING

from film.brush import noise
from film.score import FIRST_GATE, SECOND_GATE
from film.second import PEAK
from film.space import add, cross, dot, ease, film_pose, mix, pitch, polar, roll, scale, yaw
from geomotif.fibrations import hopf_fiber
from geomotif.spatial import Camera

from .project import Plot

if TYPE_CHECKING:
    from film.score import Arm
    from film.space import Point3

    from .project import Emit

_ORIGIN: Point3 = (0.0, 0.0, 0.0)
_FIRST_DROP = 108877
_SECOND_DROP = 187627
_FIRST_ATTACKS = (*(arm.time for arm in FIRST_GATE), _FIRST_DROP)
_CHAMBER_ATTACKS = (153173, 153408, 153525, 153642, 153759, 153877, *PEAK.attacks)
_RAIN = tuple(
    (
        tau * noise(19 * j + 61),
        2.4 + 21 * noise(3 * j + 11),
        200 + 52 * noise(65 * j + 9),
        0.26 + 0.74 * noise(5 * j + 39),
    )
    for j in range(366)
)


def _flash(age: float, decay: float) -> float:
    return exp(-age / decay) if age >= 0 else 0.0


def _pulse(attacks: tuple[int, ...], t: int, decay: float) -> float:
    i = bisect_right(attacks, t)
    return exp((attacks[i - 1] - t) / decay) if i else 0.0


def _arm(p: Plot, first: int, arm: Arm, t: int, root: float, spacing: float, alpha: float) -> None:
    age = t - arm.time
    if age < 0 or alpha < 0.002:
        return
    u = min(1.0, age / arm.duration)
    progress = 0.84 * u + 0.16 * ease(0, 1, u)
    far = root + arm.length * spacing
    source, target = (far, root) if arm.inward else (root, far)
    tip = source + (target - source) * progress
    activity = _flash(age, 285)
    width = 0.064 + 0.018 * arm.speed
    axis = polar(1, arm.angle)
    tangent = roll(axis, pi * 0.5)

    def at(r: float, across: float, z: float = 0.0) -> Point3:
        return add(add(scale(axis, r), tangent, across), (0.0, 0.0, z))

    # The native line counter advances even when the projection culls a stroke.
    for offset, edge in ((0, width), (2, -width)):
        p.line(
            first + offset, at(source, edge), at(tip, edge), 2.4, (0.48 + 0.45 * activity) * alpha
        )
        p.line(first + offset + 1, at(source, edge, 0.3), at(tip, edge, 0.3), 1.6, 0.37 * alpha)
    p.line(first + 4, at(source, 0), at(tip, 0), 3.5, (0.53 + 0.47 * activity) * alpha)
    direction = -1 if arm.inward else 1
    notches = ceil(arm.length) - 1
    for k in range(1, notches + 1):
        notch = root + spacing * k
        on = ease(0.02, 0.12, (tip - notch) * direction)
        p.line(first + 4 + k, at(notch, -0.16), at(notch, 0.16), 2.15, 0.85 * alpha * on)
    head = at(tip, 0, -0.06)
    back = tip - direction * 0.21
    arrow = first + 5 + notches
    p.line(arrow, at(back, -0.166), head, 3, alpha)
    p.line(arrow + 1, head, at(back, 0.166), 3, alpha)
    p.line(arrow + 2, at(tip, -0.17), at(tip, 0.17), 1.2, 0.52 * alpha)
    p.dot(first + 4000, at(source, 0), 2.4, alpha)
    p.star(first + 2000, head, 2.6 + 3.5 * activity, alpha)


def _tunnel(
    p: Plot, t: int, z: float, u: float, thrust: float, collapse: float, *, second: bool
) -> None:
    drop = _SECOND_DROP if second else _FIRST_DROP
    tear = ease(185986 if second else 107525, drop, t)
    rush = ease(186756 if second else 108175, drop + 40, t)
    spin = (1 if second else -1) * (0.17 * u + 0.65 * thrust)
    sides = 10 if second else 12
    lens = p.cam.focal
    reach = 468 if second else 515
    tunnel = replace(p, cam=replace(p.cam, focal=lens + (reach - lens) * tear))

    def rim(q: float, k: int) -> Point3:
        twist = (1 - 1.75 * rush) * 1.28 * q
        phase = spin + tau * k / sides + twist + 0.16 * tear * sin(pi * q)
        old = 2.35 - 17 * q + 23 * collapse
        curve = (1 - q) ** (1 + 1.75 * rush)
        ahead = z + (4.7 + (-3.6 - 4.7) * rush) + (17 + 39 * rush) * curve
        depth = old + (ahead - old) * tear
        radius = 6.22 + 2.55 * q * q + q * q * 3.1 * tear
        return polar(radius, phase, depth)

    # Each cross-section precedes the ribs to the next one in the record stream.
    count = 26
    sections = [tuple(rim(j / count, k) for k in range(sides + 1)) for j in range(count + 1)]
    for j, section in enumerate(sections):
        wave = (0.5 + 0.5 * cos(14 * (j / count) - 38 * thrust)) ** 8
        for k in range(sides):
            tunnel.line(
                5000 + 32 * j + k,
                section[k],
                section[k + 1],
                1.98 + 1.72 * rush,
                (0.41 + 0.37 * wave) * (0.88 + 0.12 * tear),
            )
        if j < count:
            for k in range(sides):
                tunnel.line(
                    1000 + 20 * j + k,
                    section[k],
                    sections[j + 1][k],
                    1.95 + 1.4 * rush,
                    0.55 + 0.38 * tear,
                )
    aperture = ease(440, 58, drop - t)
    for k in range(sides):
        toe = sections[0][k]
        mouth = mix(toe, (0, 0, z + 28), aperture)
        tunnel.line(2000 + k, mouth, mix(toe, sections[-1][k], rush), 3.2, 0.87 * rush)


def _expanding_star(p: Plot, t: int) -> None:
    star = PEAK.star
    spread = ease(185752, 187608, t)
    focal = (645 + (499 - 645) * spread) * (1 + ease(187464, 187660, t) * 0.77)
    walk = replace(p, cam=replace(p.cam, focal=focal), alpha=p.alpha * ease(187660, 187542, t))
    start = _ORIGIN
    for j, (at, spoke, reach) in enumerate(zip(star.times, star.order, star.reach, strict=True)):
        age = t - at
        if age < 0:
            break
        end = polar((6.55 + 0.4 * spread) * reach, pi / 2 - tau * spoke / star.sides, -0.06 * j)
        walk.line(3200 + j, start, mix(start, end, ease(0, 87, age)), 3.65, _flash(age, 634))
        walk.star(3300 + j, end, 5.3, _flash(age, 390))
        start = end


def _launch(emit: Emit, t: int, *, second: bool) -> None:
    event, drop = (183877, _SECOND_DROP) if second else (105127, _FIRST_DROP)
    if second:
        alpha = ease(182500, event, t) * ease(187698, drop, t)
    else:
        alpha = ease(103920, event, t) * ease(108941, drop, t)
    u = max(0.0, min(1.0, (t - event) / 3750))
    kick = ease(185752 if second else 107939, drop, t)
    thrust = u ** (3.6 if second else 4.5)
    collapse = u ** (2.4 if second else 4.0)
    fov = 1 - (0.73 if second else 0.39) * collapse
    snap = ease(0, 122 if second else 206, drop - t)
    lens = 667 * fov * snap + 4
    z = -16.7 + 1.24 * u + (8.4 if second else 3.1) * thrust
    bank = (-1 if second else 1) * sin(tau * u)
    cam = film_pose(
        Camera(
            eye=(1.5 * bank, -0.75 * sin(pi * u), z),
            target=(0, 0, 0.7),
            focal=lens,
            roll=0.066 * bank,
        )
    )
    p = Plot(emit, 10 if second else 4, cam, alpha)
    _tunnel(p, t, z, u, thrust, collapse, second=second)

    root, spacing = (2.11, 0.94) if second else (1.94, 1.18)
    for k, opacity in enumerate((0.87, 0.4)):
        r = root - 0.095 * k
        p.ring(3100 + k, _ORIGIN, (r, 0, 0), (0, r, 0), opacity)
    for j, arm in enumerate(SECOND_GATE if second else FIRST_GATE):
        fade = 1 - 0.72 * kick if second else 1.0
        if not second and j < 8:
            fade *= 1 - 0.75 * ease(107790, 108055, t)
            if j < 2:
                retrace = FIRST_GATE[7 - j].time
                fade *= 1 - 0.76 * ease(retrace, retrace + 194, t)
        _arm(p, 100000 + 10000 * j, arm, t, root, spacing, fade)
    if second:
        _expanding_star(p, t)

    shock = PEAK.pulse(t, 92) if second else _pulse(_FIRST_ATTACKS, t, 92)
    length = 0.065 + (19 if second else 15) * (0.36 * thrust + 0.52 * kick + 0.12 * kick * shock)
    for j, (angle, radius, distance, opacity) in enumerate(_RAIN):
        depth = fmod(distance - 4 * u - thrust * 66, 52) - 2
        start = polar(radius, angle, z + depth)
        p.line(3500 + j, start, add(start, (0, 0, length)), 1.65, opacity * ease(50, 23, depth))


def _vault(p: Plot, s: float, spin: float, tunnel: float, hit: float, credit: float) -> None:
    ink = (0.26 + 0.19 * hit) * (0.28 + 0.72 * spin) * (1 - 0.6 * credit)
    for j in range(19):
        z, r = -8 + j * 1.82, 5.5 + 0.3 * cos(0.72 * j + s)
        angle = 0.04 * sin(s * 0.3 + 0.5 * j) + 0.39 * cos(j * 0.3) * tunnel
        turn = 0.02 * cos(0.5 * j + 0.3 * s) - 0.11 * sin(0.3 * j) * tunnel
        corners = tuple(
            roll((x * 1.46 * r, y * r, z), angle) for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1))
        )
        for k, v in enumerate(corners):
            p.line(50 + j * 4 + k, v, corners[(k + 1) % 4], 2.3, ink * 1.4)
            if j < 18:
                p.line(200 + j * 4 + k, v, add(roll(v, turn), (0, 0, 1.82)), 1.5, 0.84 * ink)


def _fibres(p: Plot, s: float, spin: float, hit: float) -> None:
    latitude = 0.42 + 0.35 * spin + 0.09 * sin(s * 0.94) + hit * 0.035
    angle = 0.26 * s

    def thread(w: float, offset: float) -> Point3:
        point = hopf_fiber(w, offset, latitude, scale=2.04)
        return yaw(pitch(point, 0.33 + angle), angle * 0.62)

    for j in range(31):
        d = tau * j / 31 + 0.37 * s
        # Three samples recover the circumcentre of the projected Hopf fibre.
        x = thread(0, d)
        u, v = add(thread(tau / 3, d), x, -1), add(thread(2 * tau / 3, d), x, -1)
        n = cross(u, v)
        delta = add(scale(cross(v, n), dot(u, u)), cross(n, u), dot(v, v))
        centre = add(x, delta, 1 / (2 * dot(n, n)))
        radius = add(x, centre, -1)
        normal = scale(n, 1 / sqrt(dot(n, n)))
        ink = (0.42 + 0.4 * cos(d * 2 + 0.66 * s) ** 6 + 0.16 * hit) * spin
        p.ring(300 + j, centre, radius, cross(normal, radius), ink)
        if j % 3 == 0:
            p.dot(350 + j, thread(tau * (0.13 * s + 0.41 * j), d), 2.7 + hit, spin)


def _strings(p: Plot, t: int, s: float, spin: float) -> None:
    def string(a: float, sign: int, radius: float, depth: float, shake: float) -> Point3:
        sway = shake * sin(pi * a)
        return (sign * (radius + sway), (a - 0.5) * 11, depth + sway * 0.42)

    for k, at in enumerate(PEAK.plucks):
        age = t - at
        q = _flash(age, 570)
        shake = 0.55 * q * sin(0.044 * age)
        radius, depth = 3.93 + k * 0.62, 1.54 * sin(k + 0.21 * s)
        for i, sign in enumerate((1, -1), start=2 * k):
            points = tuple(string(h * 0.25, sign, radius, depth, shake) for h in range(5))
            for h in range(4):
                p.line(
                    400 + i * 4 + h, points[h], points[h + 1], 1.7 + 2 * q, spin * (0.35 + 0.63 * q)
                )
            p.star(500 + i, string(ease(0, 930, age), sign, radius, depth, shake), 4.75, q)


def _chamber(emit: Emit, t: int) -> None:
    s = (t - 153877) * 0.001
    spin, tunnel = ease(160000, 169100, t), ease(176377, 184500, t)
    angle = 0.44 * sin((s - 5) * 0.36) * spin
    hit = 0.0
    for at in PEAK.claps:
        hit += _flash(t - at, 105)
    entry = ease(153300, 154890, t)
    credit = ease(154077, 155300, t) * ease(160823, 159016, t)
    eye = yaw((0.0, 1.74 * sin(0.35 * s) * spin, -12.5 + 1.6 * spin + 0.38 * cos(0.45 * s)), angle)
    cam = film_pose(Camera(eye=eye, focal=676 - 127 * tunnel, roll=0.073 * sin(0.62 * s) * spin))
    p = Plot(emit, 8, cam, ease(153180, 154077, t) * ease(184500, 182430, t))

    drop = 0.08 + 3.15 * entry + 1.92 * spin
    ink = (1 - 0.93 * credit) * (0.68 - 0.56 * spin)
    for k in range(12):
        p.ring(k, _ORIGIN, yaw((drop, 0, 0), pi * k / 12 + 0.08 * s), (0, drop, 0), ink)
    p.star(15, _ORIGIN, 6 + _pulse(_CHAMBER_ATTACKS, t, 145), 0.9 * (1 - credit))
    _vault(p, s, spin, tunnel, hit, credit)
    _fibres(p, s, spin, hit)
    _strings(p, t, s, spin)


def _spiral_walk(emit: Emit, t: int) -> None:
    p = Plot(emit, 9, film_pose(Camera(eye=(0, 0, -16.7), focal=671)))
    wind, seat = ease(182353, 183877, t), ease(183350, 184330, t)
    spiral = PEAK.spiral

    def site(i: int) -> Point3:
        _, x, y = spiral[i]
        u = ease(183695 - 6 * i, 184345 - 36 * i, t)
        r = 7.78 + (3.05 - 7.78) * u
        point = (x * r, y * r, (i - 13) * 0.081 * (1 - seat))
        return roll(yaw(point, 0.36 * (1 - wind)), 0.15 * (1 - wind))

    for i, (at, _, _) in enumerate(spiral):
        age = t - at
        if age < 0:
            break
        ink = ease(184800 + 25 * i, 183655 + 24 * i, t)
        start = site(i)
        p.star(i, start, 3 + 5 * _flash(age, 345), ink)
        if i + 1 < len(spiral):
            progress = min(1.0, age / (spiral[i + 1][0] - at))
            p.line(i + 16, start, mix(start, site(i + 1), progress), 4.1, ink)


def draw(emit: Emit, t: int) -> None:
    """Emit active family scenes in film order.

    The parent can call this over a superset of the scene times. The four
    half-open intervals and the order of their overlaps are applied here.
    """
    if 103920 <= t < 108941:
        _launch(emit, t, second=False)
    if 153180 <= t < 184500:
        _chamber(emit, t)
    if 182353 <= t < 185240:
        _spiral_walk(emit, t)
    if 182500 <= t < 187698:
        _launch(emit, t, second=True)
