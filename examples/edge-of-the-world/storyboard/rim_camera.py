"""Keep the two camera views of the meridian portal in the same shot clock."""

from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
from math import cos, pi, sin, sqrt
from typing import TYPE_CHECKING

from film.accent import drums
from film.basin import CROWN
from film.basin import camera as nave_camera
from film.crossing import approach, vantage
from film.space import add, cross, dot, ease, film_pose, mix, pitch, scale, xz, yaw
from film.stone import OCULUS_RADIUS
from geomotif.spatial import Camera

if TYPE_CHECKING:
    from film.space import Point3
    from geomotif.spatial import CameraPose


def _axis(vector: Point3) -> Point3:
    return scale(vector, 1 / sqrt(dot(vector, vector)))


def _carry(vector: Point3) -> Point3:
    return yaw(pitch(vector, pi), 2.08)


def _return_view(t: int) -> CameraPose:
    # The orbit is fully turned by the time the choir starts to come into view.
    depart = ease(267000, 291700, t)
    eye = mix(
        (6 - 2.2, 3.75 - 0.72, 13),
        xz(33 - 22 * depart, -0.95 + 3.06 + 0.25 * depart, 19.6 + 28 * depart),
        1,
    )
    gaze = mix((0, 1.90 + 0.83, 19.54), (0, 0, 0), 1)
    pose = film_pose(Camera(eye=eye, target=gaze, focal=494 + 95 * depart, roll=0.07 * sin(pi)))

    # Match the oculus as a whole circle, using a half turn and change of units.
    home = film_pose(nave_camera(t, coda=True))
    match = ease(275127, 287000, t)
    end = scale(_carry(add(home.eye, (0, -CROWN, 0))), 20 / OCULUS_RADIUS)
    forward = _axis(mix(pose.forward, _carry(home.forward), match))
    right = _axis(cross(mix(pose.vertical, _carry(home.vertical), match), forward))
    return replace(
        pose,
        eye=mix(pose.eye, end, match),
        forward=forward,
        right=right,
        vertical=cross(forward, right),
        focal=pose.focal + (home.focal - pose.focal) * match,
    )


@lru_cache(maxsize=16)
def edge_view(t: int) -> CameraPose:
    """Project the orbit outside the disk, including the framing through the tear."""
    if t > 275127:
        return _return_view(t)
    pose = film_pose(vantage(t))
    beat = drums(t)
    if not beat.kick and not beat.snare:
        return pose
    # The beat rolls the completed basis, including the roll of the original shot.
    angle = 0.0043 * beat.side * beat.snare
    c, s = cos(angle), sin(angle)
    return replace(
        pose,
        focal=pose.focal * (1 + (beat.drive if beat.kick else 0) + 0.004 * beat.snare),
        right=add(scale(pose.right, c), pose.vertical, s),
        vertical=add(scale(pose.vertical, c), pose.right, -s),
    )


def portal_view(t: int) -> CameraPose:
    """Walk through the glass with the near camera."""
    return film_pose(approach(t))
