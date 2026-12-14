"""Sightlines shared by the sky, knot and bottle delivery scenes."""

from __future__ import annotations

from dataclasses import replace
from math import cos, pi, sin, sqrt, tau
from typing import TYPE_CHECKING

from film.accent import drums
from film.basin import CROWN
from film.basin import camera as basilica_camera
from film.reversal import journey
from film.space import add, cross, dot, ease, film_pose, mix, pitch, scale, xz, yaw
from film.stone import OCULUS_RADIUS
from geomotif.spatial import Camera

if TYPE_CHECKING:
    from film.space import Point3
    from geomotif.spatial import CameraPose

GATE_CENTER = (0.0, 3.32, 20.38)
DISK_RADIUS = 20.0


def _blend(a: float, b: float, u: float) -> float:
    return a + (b - a) * u


def direction(v: Point3) -> Point3:
    """Normalize with the same dot product used for projection."""
    return scale(v, 1 / sqrt(dot(v, v)))


def drive(pose: CameraPose, t: int) -> CameraPose:
    """Apply take 18's drum response after the camera axes are set."""
    beat = drums(t)
    if beat.kick == 0 and beat.snare == 0:
        return pose
    angle = 0.0043 * beat.side * beat.snare
    c, s = cos(angle), sin(angle)
    return replace(
        pose,
        focal=pose.focal * (1 + beat.drive + 0.004 * beat.snare),
        right=add(scale(pose.right, c), pose.vertical, s),
        vertical=add(scale(pose.vertical, c), pose.right, -s),
    )


def road_pose(t: int) -> CameraPose:
    """Open the pinhole into the knot and align the three triangle arms."""
    seconds = (t - 187627) * 0.001
    glide = min(1.0, max(0.0, seconds / 5.61))
    reach = 1 - (1 - glide) ** 1.71
    leave = ease(194420, 199860, t)
    eye = add(
        add(
            mix((0, 0, -40), (0, 0, 0), reach),
            (1.24 * sin(tau * glide), 0.95 * sin(pi * glide), 0),
        ),
        (10 * leave, 4.7 * sin(pi * leave), 7.3 * leave),
    )
    target = (-3.2 * leave, 0.8 * leave, 12.0)
    bank = -0.235 * sin(tau * glide) - 0.32 * sin(pi * leave)
    gain = min(1.0, max(0.0, (t - 187627) / 632)) ** 0.51
    pose = film_pose(
        Camera(
            eye=eye, target=target, focal=6 + (431 + 233 * reach - 152 * leave) * gain, roll=bank
        )
    )
    return drive(pose, t)


def _carry(v: Point3) -> Point3:
    return yaw(pitch(v, pi), 2.08)


def _oculus(pose: CameraPose, t: int) -> CameraPose:
    home = film_pose(basilica_camera(t, coda=True))
    match = ease(275127, 287000, t)
    eye = scale(_carry(add(home.eye, (0, CROWN, 0), -1)), DISK_RADIUS / OCULUS_RADIUS)
    forward = direction(mix(pose.forward, _carry(home.forward), match))
    right = direction(cross(mix(pose.vertical, _carry(home.vertical), match), forward))
    return replace(
        pose,
        eye=mix(pose.eye, eye, match),
        forward=forward,
        right=right,
        vertical=cross(forward, right),
        focal=_blend(pose.focal, home.focal, match),
    )


def _walk_to_gate(t: int) -> CameraPose:
    start = (3.8, 3.03, 13.0)
    progress = min(1.0, max(0.0, (t - 247627) / 3750))
    walk = progress * progress * (1.73 - 0.73 * progress)
    eye = mix(start, GATE_CENTER, walk)
    ray = mix(
        add((0, 2.73, 19.54), start, -1),
        yaw((0, 0, 7), -0.355),
        ease(247627, 251377, t),
    )
    return film_pose(
        Camera(
            eye=eye, target=add(eye, ray), focal=620 - 58 * walk, roll=-0.08 * sin(pi * progress)
        )
    )


def sky_pose(t: int) -> CameraPose:
    """Follow the disk and hold the foreground camera during the tear."""
    if t < 226300:
        return drive(film_pose(journey(t)), t)
    if 247394 <= t < 249502:
        return _walk_to_gate(t)

    lift = ease(220428, 226300, t)
    land = ease(226300, 233500, t)
    push = ease(247627, 258877, t)
    turn = ease(249502, 273877, t)
    depart = ease(267000, 291700, t)
    arc = ease(232627, 247627, t)
    eye = mix((-1, 2.9, -10), (-7, 33, -15), lift)
    gaze = mix((2, 2.1, 5), (0, 0, 1), lift)
    eye = mix(eye, (6 - 2.2 * arc, 3.75 - 0.72 * arc, 12 + arc), land)
    gaze = mix(gaze, (0, 1.90 + arc * 0.83, 19.54), land)

    angle = -0.95 + 3.06 * turn + 0.25 * depart
    aft = xz(12 + 21 * turn - 22 * depart, angle, 6.1 + 13.5 * turn + 28 * depart)
    center = (0.0, 3.32 * (1 - turn), 20.45 * (1 - turn))
    gaze = mix(gaze, center, push)
    eye = mix(eye, add(center, aft), push)
    roll = (
        -0.10 * sin(pi * lift)
        + 0.08 * sin(pi * land)
        - 0.07 * sin(pi * arc)
        + 0.16 * sin(pi * turn)
    )
    focal = 495 + 125 * land - 126 * push + 95 * depart

    if 249502 <= t < 272002:
        dive = ease(247627, 257002, t)
        azimuth = 0.56 + 0.000065 * (t - 247627)
        hand = ease(258877, 272002, t)
        distant = xz(_blend(95, 31, dive), azimuth, _blend(61, 13.6, dive))
        look = mix((0, -10.6, 1), (0, 3.4, 15), ease(249502, 257002, t))
        eye = mix(distant, eye, hand)
        gaze = mix(look, gaze, hand)
        focal = _blend(566, focal, hand)
        roll = _blend(0.12 * sin(pi * dive), roll, hand)

    pose = film_pose(Camera(eye=eye, target=gaze, focal=focal, roll=roll))
    if t > 275127:
        pose = _oculus(pose, t)
    return drive(pose, t)
