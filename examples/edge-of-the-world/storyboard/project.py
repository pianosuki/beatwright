"""Project a named world feature to the 1280 by 720 film gate."""

from __future__ import annotations

from dataclasses import dataclass
from math import atan2, cos, hypot, isfinite, pi, sin, sqrt
from typing import TYPE_CHECKING, Self

from film.space import add, dot, mix, scale, unit

if TYPE_CHECKING:
    from film.space import Point3
    from geomotif.spatial import CameraPose

    from .emitter import Emit as Emit


def view(cam: CameraPose, point: Point3) -> Point3:
    """Transform a world point into right, up and forward coordinates."""
    d = add(point, cam.eye, -1)
    return dot(d, cam.right), dot(d, cam.vertical), dot(d, cam.forward)


def screen(cam: CameraPose, point: Point3) -> Point3:
    """Project a point already in front of the camera and retain its depth."""
    x, y, z = point
    return 640 + x * cam.focal / z, 360 - y * cam.focal / z, z


def weight(focal: float, z: float) -> float:
    """Return the projected multiplier for a brush at this depth."""
    return max(0.18, min(4.5, focal / (70 * z)))


@dataclass(frozen=True, slots=True)
class Plot:
    """Draw one layer. Keep feature IDs stable through movement and temporary clipping."""

    emit: Emit
    scene: int
    cam: CameraPose
    alpha: float = 1.0

    def screen(
        self: Self,
        feature: int,
        texture: str,
        x: float,
        y: float,
        width: float,
        height: float,
        angle: float,
        opacity: float = 1.0,
        taper: float = 0.0,
    ) -> None:
        """Submit a rectangle with its center, full dimensions and clockwise angle."""
        opacity *= self.alpha
        if opacity < 0.016 or min(width, height) < 0.035 or max(width, height) > 5800:
            return
        if not isfinite(x + y + width + height + angle + opacity + taper):
            raise ValueError("A sprite needs finite geometry")
        c, s = abs(cos(angle)), abs(sin(angle))
        if abs(x - 640) > 650 + 0.5 * (c * width + s * height) or abs(y - 360) > 370 + 0.5 * (
            s * width + c * height
        ):
            return
        self.emit(
            self.scene, feature, texture, x, y, width, height, angle, min(1.0, opacity), taper
        )

    def line(
        self: Self, feature: int, a: Point3, b: Point3, width: float = 1.5, opacity: float = 1.0
    ) -> None:
        """Clip the segment and recover the taper at its visible endpoints."""
        if opacity * self.alpha < 0.016:
            return
        self.emit.line(self.scene, feature, self.cam, a, b, width, opacity, self.alpha)

    def star(
        self: Self, feature: int, center: Point3, radius: float = 3.0, opacity: float = 1.0
    ) -> None:
        """Reserve the fine star texture for the guide and the fractures."""
        v = view(self.cam, center)
        if v[2] < max(0.16, self.cam.near):
            return
        x, y, z = screen(self.cam, v)
        fine = (
            self.scene == 15
            or (self.scene == 13 and 29000 <= feature < 100000)
            or (self.scene == 3 and feature == 32000)
        )
        size = min(740.0, max(4.0, (42 if fine else 26) * radius * weight(self.cam.focal, z)))
        self.screen(feature, "flare" if fine else "star", x, y, size, size, 0, opacity)

    def dot(
        self: Self, feature: int, center: Point3, radius: float = 1.5, opacity: float = 1.0
    ) -> None:
        """Draw a circular point."""
        v = view(self.cam, center)
        if v[2] >= max(0.16, self.cam.near):
            x, y, z = screen(self.cam, v)
            size = min(150.0, max(1.6, 2.5 * radius * weight(self.cam.focal, z)))
            self.screen(feature, "dot", x, y, size, size, 0, opacity)

    def stamp(
        self: Self,
        feature: int,
        texture: str,
        center: Point3,
        u: Point3,
        v: Point3,
        opacity: float = 1.0,
    ) -> None:
        """Keep the longer axis and the projected area of a planar decal."""
        p = view(self.cam, center)
        if p[2] < max(0.18, self.cam.near) or self.alpha * opacity < 0.016:
            return

        def axis(displacement: Point3) -> tuple[float, float]:
            x, y, z = add(view(self.cam, add(center, displacement)), p, -1)
            k = self.cam.focal / p[2]
            return (x - p[0] * z / p[2]) * k, (-y + p[1] * z / p[2]) * k

        a, b = axis(u)
        c, d = axis(v)
        w, h = sqrt(a * a + b * b), sqrt(c * c + d * d)
        if min(w, h) < 0.01:
            return
        if w > h:
            angle = atan2(b, a)
            h = abs(a * d - b * c) / w
        else:
            angle = atan2(c, -d)
            w = abs(a * d - b * c) / h
        x, y, _ = screen(self.cam, p)
        self.screen(feature, texture, x, y, w * 2, h * 2, angle, opacity)

    def ring(
        self: Self, feature: int, center: Point3, u: Point3, v: Point3, opacity: float = 1.0
    ) -> None:
        """Diagonalize the projected conic, including its shift away from the center."""
        if self.alpha * opacity < 0.016:
            return
        p = view(self.cam, center)
        x = add(view(self.cam, add(center, u)), p, -1)
        y = add(view(self.cam, add(center, v)), p, -1)
        d = p[2] * p[2] - x[2] * x[2] - y[2] * y[2]
        if d < 0.02 or p[2] < max(0.16, self.cam.near):
            return
        m = scale(add(add(scale(p, p[2]), x, -x[2]), y, -y[2]), 1 / d)
        a = m[0] * m[0] + (x[0] * x[0] + y[0] * y[0] - p[0] * p[0]) / d
        b = m[1] * m[1] + (x[1] * x[1] + y[1] * y[1] - p[1] * p[1]) / d
        cross = -m[0] * m[1] - (x[0] * x[1] + y[0] * y[1] - p[0] * p[1]) / d
        delta = hypot(a - b, 2 * cross)
        focal = self.cam.focal
        major = focal * sqrt(max(0.0, (a + b + delta) / 2))
        minor = focal * sqrt(max(0.0, (a + b - delta) / 2))
        if major >= 0.65 and minor >= 0.2:
            self.screen(
                feature,
                "ring",
                640 + focal * m[0],
                360 - focal * m[1],
                major * (2 / 0.96),
                minor * (2 / 0.96),
                0.5 * atan2(2 * cross, a - b),
                opacity,
            )

    def triangle(self: Self, feature: int, a: Point3, b: Point3, c: Point3, opacity: float) -> None:
        """Split a triangle in screen coordinates along its longest side's altitude."""
        if opacity * self.alpha < 0.016:
            return
        a, b, c = ((p[0], p[1], 0.0) for p in (a, b, c))
        if outside(a, b, c, 2):
            return

        def length(u: Point3, v: Point3) -> float:
            d = add(u, v, -1)
            return dot(d, d)

        l0, l1, l2 = length(b, a), length(c, b), length(a, c)
        if l1 > l0 and l1 >= l2:
            c, a = a, c
        elif l2 > l0:
            b, c = c, b
        if a == b:
            return
        x = unit(add(b, a, -1))
        y = (-x[1], x[0], 0.0)
        h = dot(y, add(c, a, -1))
        if abs(h) < 0.38:
            return
        foot = add(c, y, -h)
        for side, d in enumerate((a, b)):
            if self.scene == 5 and 100000 <= feature < 900000 and outside(d, foot, c, 6):
                continue
            w = sqrt(length(d, foot))
            if w < 0.36:
                continue
            theta = atan2(x[1], x[0]) + (pi if h < 0 else 0)
            self.screen(
                feature + side,
                "east" if side == (h > 0) else "west",
                (d[0] + c[0]) * 0.5,
                (d[1] + c[1]) * 0.5,
                w + 0.32,
                abs(h) + 0.32,
                theta,
                opacity,
            )

    def quad(
        self: Self, feature: int, a: Point3, b: Point3, c: Point3, d: Point3, opacity: float
    ) -> None:
        """Clip the four world corners and project the surviving fan."""
        if self.alpha * opacity < 0.016:
            return
        corners = [view(self.cam, p) for p in (a, b, c, d)]
        near = max(0.6, self.cam.near)
        visible = []
        for i, x in enumerate(corners):
            y = corners[(i + 1) % 4]
            if x[2] >= near:
                visible.append(screen(self.cam, x))
            if (x[2] >= near) != (y[2] >= near):
                visible.append(screen(self.cam, mix(x, y, (near - x[2]) / (y[2] - x[2]))))
        for j in range(2, len(visible)):
            self.triangle(feature + 2 * (j - 2), visible[0], visible[j - 1], visible[j], opacity)


def outside(a: Point3, b: Point3, c: Point3, pad: float) -> bool:
    """Cull only triangles entirely outside one side of the padded gate."""
    return (
        max(a[0], b[0], c[0]) < -pad
        or max(a[1], b[1], c[1]) < -pad
        or min(a[0], b[0], c[0]) > 1280 + pad
        or min(a[1], b[1], c[1]) > 720 + pad
    )
