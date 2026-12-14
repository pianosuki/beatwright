"""The film uses x to the right, y upward and z along the initial view."""

from __future__ import annotations

from math import cos, dist, sin, sqrt

from geomotif.spatial import Camera, CameraPose

type Point3 = tuple[float, float, float]


def dot(a: Point3, b: Point3) -> float:
    """Project onto an axis of unit length or take a general dot product."""
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def ease(start: float, end: float, t: float) -> float:
    """Smooth the rise from start to end. Reversing the bounds makes it fall."""
    u = min(1.0, max(0.0, (t - start) / (end - start)))
    return u * u * (3 - 2 * u)


def add(a: Point3, b: Point3, scale: float = 1.0) -> Point3:
    """Add a scaled displacement to a point."""
    return (a[0] + scale * b[0], a[1] + scale * b[1], a[2] + scale * b[2])


def mix(a: Point3, b: Point3, u: float) -> Point3:
    """Interpolate two points along a straight line."""
    return add(a, add(b, a, -1), u)


def yaw(point: Point3, angle: float) -> Point3:
    """Rotate around the vertical axis."""
    x, y, z = point
    return (x * cos(angle) + z * sin(angle), y, z * cos(angle) - x * sin(angle))


def xz(radius: float, angle: float, y: float = 0.0) -> Point3:
    """Locate a point on a horizontal ring."""
    return radius * cos(angle), y, radius * sin(angle)


def polar(radius: float, angle: float, z: float = 0.0) -> Point3:
    """Locate a point on an upright ring."""
    return (radius * cos(angle), radius * sin(angle), z)


def scale(p: Point3, factor: float) -> Point3:
    """Multiply all three coordinates by a scalar."""
    return p[0] * factor, p[1] * factor, p[2] * factor


def roll(a: Point3, theta: float) -> Point3:
    """Rotate around the depth axis."""
    x, y, z = a
    return x * cos(theta) - y * sin(theta), y * cos(theta) + x * sin(theta), z


def pitch(p: Point3, a: float) -> Point3:
    """Rotate about the horizontal axis."""
    x, y, z = p
    return x, y * cos(a) - z * sin(a), y * sin(a) + z * cos(a)


def cross(a: Point3, b: Point3) -> Point3:
    """Take the cross product in world space."""
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def unit(a: Point3) -> Point3:
    """Normalize a nonzero direction."""
    return scale(a, 1 / dist(a, (0, 0, 0)))


def film_pose(camera: Camera) -> CameraPose:
    """Keep the reference camera's operation order on subpixel silhouettes.

    A window return can clip down to a single point. Rounding either
    endpoint differently can switch which pixel column it occupies.
    """

    def axis(p: Point3) -> Point3:
        return scale(p, 1 / sqrt(dot(p, p)))

    forward = axis(add(camera.target, camera.eye, -1))
    a = axis(cross(camera.up, forward))
    b = cross(forward, a)
    c, s = cos(camera.roll), sin(camera.roll)
    return CameraPose(
        eye=camera.eye,
        right=add(scale(a, c), b, s),
        vertical=add(scale(b, c), a, -s),
        forward=forward,
        near=camera.near,
        focal=camera.focal,
        orthographic=camera.orthographic,
    )
