"""Draw spire silhouettes and three-storey masonry for the balanced city."""

from __future__ import annotations

from dataclasses import replace
from math import atan2, hypot
from typing import TYPE_CHECKING

from film.cityview import fog, in_view, land_left, land_right
from film.district import _CAP_LEVEL, _Tower, _tower, _TowerPose
from film.space import add, cross, dot, ease, mix, scale, unit

from .project import screen, view

if TYPE_CHECKING:
    from film.cityview import Terrain
    from film.illumination import DrumPhase, Voice

    from .project import Plot


def _plan() -> tuple[_Tower, ...]:
    towers = []
    for row in range(19):
        for col in range(-8, 10):
            if col == 0 or (row == 9 and abs(col) < 3) or (col % 4 == 0 and row % 5 == 2):
                continue
            b = _tower(col, row)
            if b.x - b.width - 4 >= land_left(b.z) and b.x + b.width + 4 <= land_right(b.z):
                towers.append(b)
    return tuple(towers)


_TOWERS = _plan()


def _storeys(
    p: Plot,
    pose: _TowerPose,
    top: float,
    detail: float,
    body: float,
    outline: float,
    beat: Voice,
) -> None:
    b = pose.tower
    waist = b.height * (0.13 + 0.08 * b.seed)
    shoulder = b.height * (0.54 + 0.14 * b.style)
    layers = (
        (detail, 0.0, waist, 1.0, 1.0),
        (body, waist * detail, top + (shoulder - top) * detail, 0.79, 0.82),
        (detail, shoulder, top, 0.30 + 0.16 * b.style, 0.36 + 0.15 * b.seed),
    )
    base = 100000 + b.id * 1000
    for layer, (alpha, lo, hi, width, depth) in enumerate(layers):
        if alpha * p.alpha < 0.016:
            continue
        w, z = width * b.width, depth * b.depth
        bottom, rim = pose.ring(lo, w, z), pose.ring(hi, w, z)
        panel = replace(p, alpha=alpha * p.alpha)
        edge = replace(p, alpha=alpha * outline)
        level = base + layer * 100
        center, upper = pose.center((lo + hi) * 0.5), pose.center(hi)
        roof = ease(-0.03, 0.16, dot(unit(add(p.cam.eye, upper, -1)), unit(add(upper, center, -1))))
        panel.quad(level + 80, *rim, roof * 0.97)
        lit = []
        for k in range(4):
            j = (k + 1) % 4
            feature = level + k * 20
            a, r, c, d = bottom[k], bottom[j], rim[j], rim[k]
            at = scale(add(add(add(a, r), c), d), 0.25)
            normal = unit(
                cross(add(add(add(d, c), a, -1), r, -1), add(add(add(r, c), a, -1), d, -1))
            )
            if dot(normal, add(at, center, -1)) < 0:
                normal = scale(normal, -1)
            front = ease(-0.028, 0.060, dot(normal, unit(add(p.cam.eye, at, -1))))
            lit.append(front)
            if front > 0.01:
                panel.quad(feature, a, r, c, d, 0.974 * front)
                if layer == 1:
                    edge.line(
                        feature + 12,
                        mix(a, d, beat.travel),
                        mix(r, c, beat.travel),
                        4.5,
                        front * beat.rail,
                    )
                    edge.line(feature + 11, a, r, 2.2, front * (0.42 + 0.55 * beat.plinth))
            edge.line(feature + 10, d, c, 2.25, max(front, 0.54 * roof) * (0.74 + 0.26 * beat.rail))
        for k in range(4):
            edge.line(level + k * 20 + 8, bottom[k], rim[k], 2.35, 0.74 * max(lit[k], lit[k - 1]))


def terraces(p: Plot, t: float, terrain: Terrain, drums: DrumPhase) -> None:
    """Submit each tower in chart order, including its far spire and near storeys."""
    cam = p.cam
    climb = ease(116200, 129400, t)
    close = ease(154500, 151700, t)
    show = p.alpha * close * (0.56 + 0.44 * climb)
    building = replace(p, alpha=show)
    for b in _TOWERS:
        pose = _TowerPose.at(b, t, terrain)
        top = b.height * _CAP_LEVEL - pose.canopy(t).separation
        floor, summit = pose.center(0), pose.center(top)
        mid = scale(add(floor, summit), 0.5)
        if not in_view(cam, mid, 0.65 * b.height + 34):
            continue
        distance = view(cam, mid)[2]
        beat = drums.voice(b.x, b.z, b.style)
        detail = ease(94, 65, distance)
        body = ease(124, 81, distance)
        outline = show * fog(distance, 300)
        if body < 1:
            a = screen(cam, view(cam, floor))
            c = screen(cam, view(cam, summit))
            x, y, _ = scale(add(a, c), 0.5)
            w = cam.focal * b.width * 2.27 / distance
            h = hypot(a[0] - c[0], a[1] - c[1])
            angle = atan2(c[0] - a[0], a[1] - c[1])
            ink = (0.81 + 0.19 * beat.rail) * outline * (1 - body)
            replace(p, alpha=ink).screen(
                10000 + 16 * b.id,
                "spire0" if b.style < 0.48 else "spire1",
                x,
                y,
                w,
                h + 0.39 * w,
                angle,
            )
        if body * show >= 0.016:
            _storeys(building, pose, top, detail, body, outline, beat)
