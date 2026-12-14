"""Fly under the bridge, fold the city upward and leave through the signature."""

from __future__ import annotations

from dataclasses import replace
from math import cos, fmod, pi, sin, tau
from typing import TYPE_CHECKING

from beatwright.author.paths import WaterPlane

from . import bridge, cityview, district, fault, scenery, signature, sky
from .accent import drums
from .brush import Pen
from .citypen import NEAR, CityPen
from .score import DUALITY
from .space import add, ease, film_pose, scale

if TYPE_CHECKING:
    from fractions import Fraction

    from geomotif.spatial import CameraPose

    from beatwright.author.paths import PathFrame, WorldBatch

    from .brush import FigurePen
    from .fault import Gestures
    from .first import FirstPeak
    from .gate import GateScore

START, END = 108758, 160823
_SIGNS = (
    (120127, (0.7, 6.85, 250), (13.45, 0, 0), (0, 13.45, 1.35), pi / 2 - 0.13, 0.99, 8.8),
    (127627, (3.2, 28, 417), (12, 0, 3), (0, 12, 1), 0.64, 0.62, 6.5),
    (135127, (-24, 49, 552), (12, 0, -3.7), (0, 12, 1), 1.5, 0.60, 6.7),
    (142627, (35, 67, 689), (23, 0, -2), (0, 23, 0), 0.46, 0.61, 6.2),
    (150127, (-6, 71, 549), (43, 0, 0), (0, 43, 3), 1.29, 0.56, 6.5),
)


def camera(t: float) -> CameraPose:
    """Apply the kick and snare to the banked city camera."""
    source = cityview.vantage(t) if t >= 147314 else cityview.city_camera(t)
    pose = film_pose(source)
    beat = drums(t)
    if not beat.kick and not beat.snare:
        return pose
    angle = 0.0043 * beat.side * beat.snare
    c, s = cos(angle), sin(angle)
    return replace(
        pose,
        right=add(scale(pose.right, c), pose.vertical, s),
        vertical=add(scale(pose.vertical, c), pose.right, -s),
        focal=pose.focal * (1 + beat.drive + 0.004 * beat.snare),
    )


def _city(f: PathFrame, view: CameraPose, t: float, score: FirstPeak) -> None:
    alpha = ease(108758, 109022, t) * ease(154500, 152400, t)
    terrain = cityview.Terrain.at(t)
    solid = replace(view, near=NEAR)
    tide = ease(108877, 109650, t) * ease(125752, 122800, t)
    if tide > 0:
        mirror = solid.reflected((0, cityview.SEA_Y, 0), (0, 1, 0))

        def underside(w: WorldBatch) -> None:
            bridge.bridge(CityPen(f, mirror, 1, w), t, score)

        f.world(
            "estuary",
            solid,
            underside,
            reference_scale=70,
            width_bounds=(0.18, 4.5),
            water=WaterPlane(cityview.SEA_Y, (t - 108877) * 0.001, alpha * tide),
        )
    if 108795 <= t < 129200:
        scenery.sky(Pen(f, view, DUALITY, alpha), t, bridge=True)
    if terrain.curvature * 71 < 0.34:
        shelf = CityPen(f, view, alpha * (1 - ease(0, 0.34, terrain.curvature * 71)))
        bridge.coast(shelf, t, terrain)
        shelf.flush()

    def buildings(w: WorldBatch) -> None:
        p = CityPen(f, solid, alpha, w)
        if terrain.curvature > 0:
            bridge.ground(p, t, terrain)
        district.district(p, t, terrain)
        bridge.bridge(p, t, score)
        bridge.air(p, t)
        district.suspended(p, t)
        if 123877 <= t < 151900:
            dt = fmod(t - 123877, 937.5) - 468.75
            if 0 <= dt <= 445:
                w.bloom(0.58 * ease(0, 44, dt) * ease(445, 112, dt) * ease(151900, 148345, t))
            district.kicks(p, t, terrain)

    f.world("city", solid, buildings, reference_scale=70, width_bounds=(0.18, 4.5))
    figures = CityPen(f, view, alpha)
    bridge.figures(figures, t, score)
    figures.flush()


def _signs(p: FigurePen, t: float, gate: GateScore, score: FirstPeak) -> None:
    # The pentagon on the horizon anticipates the first five strokes in the door.
    for at, center, u, v, phase, ink, width in _SIGNS:
        if not at <= t <= at + 3550:
            continue
        walk = []
        if at == 142627:
            for j, reach in enumerate(score.walk.reach):
                a = pi / 10 - tau * score.walk.order[j] / 5
                point = add((-47, 102, 689), (23 * cos(a), 23 * sin(a), -2 * cos(a)), reach)
                walk.append((point, gate.copper[0][j].duration))
        sky.motif(
            p,
            t,
            at,
            score.replies,
            center,
            u,
            v,
            phase,
            ink,
            width,
            steps=(2, -1 if at == 120127 else 1),
            triangle_offset=-tau * 8 / 5 if at == 120127 else -pi,
            walk=tuple(walk),
        )
    p.flush()


def fly(
    frame: PathFrame, t: float, gate: GateScore, score: FirstPeak, *, uhd: bool = False
) -> None:
    """Paint the first peak in its own layer before the seal and the second launch."""
    if START < t < 154500:
        view = camera(t)

        def city(now: Fraction, child: PathFrame) -> None:
            _city(child, view, float(now), score)

        frame.overlay("meridian", city)
        if 110000 <= t < 153877:
            _signs(Pen(frame, view, DUALITY), t, gate, score)
    if 147314 <= t < END:
        signature.maker(frame, t, ease(147314, 149014, t) * ease(160823, 160396, t), uhd=uhd)


def fractures(frame: PathFrame, t: float, gestures: Gestures) -> None:
    """Draw the two city fractures over the completed shot."""
    for index in (0, 1):
        if fault.active(index, t, gestures=gestures):
            pose = cityview.vantage(152472) if index else cityview.city_camera(137472)
            p = Pen(frame, camera(t), DUALITY)
            fault.fracture(p, pose, index, t, gestures=gestures)
            p.flush()
