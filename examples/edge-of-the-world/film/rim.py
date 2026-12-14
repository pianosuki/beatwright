"""The bottle flattens into the edge of a disk whose streets converge at infinity."""

from __future__ import annotations

from functools import cache
from math import fmod, pi, sin, tau
from typing import TYPE_CHECKING

from geomotif.spatial import Camera

from .accent import lens
from .brush import Pen, noise
from .crossing import aperture, approach, vantage
from .fault import Gestures, active, fracture
from .gate import GateScore, glint, send, threshold
from .ground import surface
from .score import DUALITY
from .sky import atlas, motif
from .space import add, ease, unit, xz

if TYPE_CHECKING:
    from fractions import Fraction

    from geomotif.spatial import Point3

    from beatwright.author.paths import PathFrame

    from .second import Peak


@cache
def _streams() -> tuple[tuple[Point3, Point3, Point3, float, float, float], ...]:
    streams = []
    for j in range(450):
        phi = tau * noise(j * 91 + 6)
        edge = xz(20.035, phi)
        streams.append(
            (
                edge,
                xz(1, phi + pi * 0.5),
                unit(edge),
                noise(j * 11 + 7),
                0.16 + 0.14 * noise(53 * j),
                0.7 + 1.9 * noise(j * 53 + 123),
            )
        )
    return tuple(streams)


def falls(p: Pen, t: float, raised: float, beat: float) -> None:
    """Reverse the direction of the falls once the eye has crossed the glass."""
    s = (t - 232627) * 0.001
    for j, (edge, tangent, out, k, speed, w) in enumerate(_streams()):
        length = 3 + 27 * k * k
        age = fmod(10 + s * speed + k * 4, 1.0)

        def at(
            u: float,
            length: float = length,
            edge: Point3 = edge,
            tangent: Point3 = tangent,
            out: Point3 = out,
        ) -> Point3:
            pos = add(edge, (0.0, (raised * 2 - 1) * length * u, 0.0))
            pos = add(pos, tangent, raised * 6 * sin(u * pi / 1.8))
            return add(pos, out, u * u * (0.13 + raised * 6))

        light = 0.2 + 0.72 * k
        name = f"falls/{j}"
        if j % 3 == 0:
            p.path(name, tuple(at(i / 12) for i in range(13)), w * 1.65, 0.41 * light)
        tip = at(age)
        p.line(name + "/tail", at(age * 0.85), tip, w + 1.95, light * (1 - age))
        p.point(name + "/light", tip, 3.3 + beat, light * (1 - age), 7)
        if j % 30 == 0:
            p.star(name + "/source", edge, 2.8 + beat, light)
    p.flush()


def _disk(
    frame: PathFrame, view: Camera, t: float, peak: Peak, gate: GateScore, *, near: bool = False
) -> Pen:
    p = Pen(frame, view, DUALITY, ease(292627, 286900, t))
    stars = ease(195127, 198900, t) * (
        0.72 - 0.50 * ease(201300, 204000, t) * ease(215100, 212000, t)
    )
    stars *= ease(286800, 279000, t)
    atlas(p, t, stars, floor_radius=20 * ease(215752, 219520, t))
    if t < 215752:
        return p
    outside = ease(247627, 256800, t)
    surface(p, t, ease(224400, 235500, t), outside, peak.pulse(t, 165))
    p.flush()
    if t > 217900:
        falls(
            Pen(frame, view, DUALITY, p.alpha * ease(217900, 220400, t)),
            t,
            outside,
            peak.pulse(t, 210),
        )
    motif(p, t, 221377, peak.attacks, (9, 10, 6), (4, 0, -0.3), (0, 3.4, 1.9), 0.6, 0.54, 4.6)
    motif(p, t, 228877, peak.attacks, (-5, 6, 10), (4, 0, 0.8), (0, 3.5, 2.0), 0.45, 0.54, 4.7)
    threshold(p, t, ease(232627, 241502, t), 0.0 if near else ease(249502, 273877, t), score=gate)
    send(p, t)
    p.flush()
    return p


def rim(frame: PathFrame, t: float, peak: Peak, gestures: Gestures, gate: GateScore) -> None:
    """Paint the distant disk once even when two openings overlap."""
    view = lens(vantage(t), t)
    if 247394 <= t < 251377:
        here = approach(t)
        outlines = aperture(here, t, gate)
        if outlines is not None:
            pen = _disk(frame, here, t, peak, gate, near=True)
            if outlines:

                def behind(now: Fraction, other: PathFrame) -> None:
                    _disk(other, view, float(now), peak, gate)

                frame.window("door", behind, masks=outlines)
            glint(pen, t)
            return
    p = _disk(frame, view, t, peak, gate)
    if active(4, t, gestures=gestures):
        fracture(p, vantage(231222), 4, t, gestures=gestures)
        p.flush()
