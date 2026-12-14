"""Fold the city's glyph strokes into the Beatwright maker credit."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import replace
from itertools import pairwise
from math import atan2, cos, hypot, pi, sin, tau
from typing import TYPE_CHECKING

from film import metropolis
from film.brush import noise
from film.cityview import BASE_Y, vantage
from film.signature import _CAP_ATTACKS, _GROUP_STARTS, _LETTERS, _along, _fold, _glyph
from film.space import add, cross, ease, film_pose, mix, pitch, polar, roll, scale, unit
from geomotif.spatial import Camera

from .project import screen, view

if TYPE_CHECKING:
    from film.cityview import Terrain
    from film.space import Point3
    from geomotif.spatial import CameraPose

    from ._street_features import StreetPlot

_ORIGIN = (0, 0, 0)
_CREDIT = film_pose(Camera(eye=(0, 0, -10), target=_ORIGIN, focal=700))
_FINAL = film_pose(vantage(155540))


def _cap(p: StreetPlot, feature: int, a: Point3, b: Point3, width: float, ink: float) -> None:
    a, b = view(p.cam, a), view(p.cam, b)
    if min(a[2], b[2]) < 0.16 or ink < 0.004:
        return
    weight = min(4.5, max(0.18, p.cam.focal / (35 * (a[2] + b[2]))))
    a, b = screen(p.cam, a), screen(p.cam, b)
    x, y, _ = scale(add(a, b), 0.5)
    dx, dy = b[0] - a[0], b[1] - a[1]
    thickness = width * weight
    p.screen(feature, "sbar", x, y, hypot(dx, dy) + thickness * 0.57, thickness, atan2(dy, dx), ink)


def _orbit(phase: float, endpoint: int) -> Point3:
    phase -= 1.65 * endpoint
    return (
        (5.83 - 0.76 * endpoint) * cos(phase),
        (4.92 - 0.93 * endpoint) * sin(phase),
        2.35 * sin(2 * phase),
    )


def _letters(p: StreetPlot, city: CameraPose, t: float, local: float) -> None:
    reveal = ease(147314, 150127, t)
    flatten = ease(153056, 155420, t)
    release = ease(154970, 155540, t)
    settle = ease(155500, 156020, t)
    exit_fade = ease(159097, 160690, t)

    def project(point: Point3, z: float) -> Point3:
        return _fold(_along(_FINAL, point, z), city, 0.1)

    for i, (ax, ay, bx, by) in enumerate(_LETTERS):
        fraction = i / len(_LETTERS)
        group = bisect_right(_GROUP_STARTS, i) - 1
        pickup = _CAP_ATTACKS[group]
        on = ease(pickup, pickup + 235, t)
        front = 33 + 76 * noise(197 * i + 5)
        back = front + 31 + 29 * noise(721 * i)
        a, b = _glyph(ax, ay), _glyph(bx, by)
        near_a, near_b = project(a, front), project(b, front)
        feature = 30000 + 8 * i
        etched = reveal * (1 - release) * (0.39 + 0.23 * noise(73 * i) + 0.34 * on)
        if etched > 0.004:
            far_a, far_b = project(a, back), project(b, back)
            p.stroke(feature + 1, near_a, far_a, 2.2, etched * (1 - 0.84 * flatten))
            p.stroke(feature + 2, far_a, far_b, 1.8, 0.68 * etched)
            p.stroke(feature + 3, near_b, far_b, 1.65, 0.71 * etched * (1 - 0.81 * flatten))
            across = scale(unit(cross(add(b, a, -1), (0, 0, 1))), 0.17)
            side_a, side_b = project(add(a, across), front), project(add(b, across), back)
            p.stroke(feature + 4, side_a, side_b, 1.5, 0.47 * etched * (1 - flatten))

        depart = exit_fade * (1 - ease(6190 + fraction * 430, 5020 + fraction * 430, local))
        phase = fraction * tau + 0.00024 * local
        end_a = mix(mix(near_a, a, settle), _orbit(phase, 0), depart)
        end_b = mix(mix(near_b, b, settle), _orbit(phase, 1), depart)
        width = front * (0.022 + 0.064 * flatten)
        optical_width = width + (8.2 - width) * settle
        _cap(
            p,
            feature,
            end_a,
            end_b,
            optical_width + (1.6 - optical_width) * depart,
            min(1.0, 0.23 * etched + flatten * (0.87 + 0.13 * on)),
        )


def _room(p: StreetPlot, city: CameraPose, terrain: Terrain, t: float, link: float) -> None:
    sec = (t - 153877) * 0.001
    room = film_pose(Camera(eye=(0, 0, -12.5 + 0.38 * cos(0.45 * sec)), target=_ORIGIN, focal=676))
    for j in range(10):
        z = -8 + j * 1.82
        r = 5.5 + 0.3 * cos(0.72 * j + sec)
        angle = 0.04 * sin(sec * 0.3 + 0.5 * j)
        extent = 148 + (211 - 148) * sin((j + 3) * pi / 24)
        lift = ease(151325 + j * 145, 153795 + j * 145, t)
        corners = tuple(
            roll((sx * 1.46 * r, sy * r, z), angle)
            for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))
        )

        rim = []
        for k in range(9):
            edge = terrain.land((k / 4 - 1) * extent, BASE_Y, 222 + 18 * (j + 3))
            wall = mix(corners[k // 2 % 4], corners[(k // 2 + 1) % 4], (k % 2) * 0.5)
            rim.append(mix(_fold(edge, city, 0.052), _fold(wall, room, 1.0), lift))

        for k, (a, b) in enumerate(pairwise(rim)):
            p.stroke(31000 + j * 8 + k, a, b, 1.7, link * (0.45 - 0.024 * j))


def _rings(p: StreetPlot, local: float) -> None:
    hold = ease(0, 1570, local) * ease(6746, 5190, local)
    pitch_angle = 0.81 - 0.58 * hold
    for k in range(3):
        r = (5.75 + 0.36 * k) * (1 + 0.1 * hold)
        spin = 0.00018 * local + 0.09 * k
        points = (roll(pitch(polar(r, tau * j / 12), pitch_angle), spin) for j in range(13))
        ink = (0.52 - 0.12 * k) * ease(0, 625, local)
        for j, (a, b) in enumerate(pairwise(points)):
            p.stroke(32100 + k * 12 + j, a, b, 1.8, ink)


def credits(p: StreetPlot, t: float, terrain: Terrain) -> None:
    """Queue the etched glyphs, room, maker captions and departing rings."""
    alpha = ease(147314, 149014, t) * ease(160823, 160396, t)
    if alpha < 0.005:
        return
    p = replace(p, world=replace(p.world, cam=_CREDIT, alpha=alpha))
    city = metropolis.camera(min(t, 155540))
    local = t - 154077
    _letters(p, city, t, local)
    link = ease(150300, 152005, t) * ease(155920, 154350, t)
    if link > 0.004:
        _room(p, city, terrain, t, link)
    captions = ease(1090, 1780, local) * ease(5260, 4750, local)
    if captions > 0.004:
        p.screen(32000, "smade_with", 640, 260, 160, 32, 0, captions)
        p.screen(32001, "sbeatwright_repo", 640, 470, 464, 32, 0, captions)
    if local >= 0:
        _rings(p, local)
