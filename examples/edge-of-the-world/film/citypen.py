"""Keep the shelf flat while the bridge and towers share a depth buffer."""

from __future__ import annotations

from typing import TYPE_CHECKING, Self

from .brush import DARK, Pen
from .cityview import view_point
from .score import DUALITY
from .space import mix

if TYPE_CHECKING:
    from geomotif.spatial import CameraPose, Point3

    from beatwright.author.paths import PathFrame, WorldBatch

type Quad = tuple[Point3, Point3, Point3, Point3]
NEAR = 0.32


class CityPen(Pen):
    """With a depth buffer, paint faces first and test all details against them."""

    view: CameraPose

    def __init__(
        self: Self,
        frame: PathFrame,
        view: CameraPose,
        alpha: float,
        batch: WorldBatch | None = None,
    ) -> None:
        super().__init__(frame, view, DUALITY, alpha)
        self.batch = batch

    def line(self: Self, name: str, a: Point3, b: Point3, width: float, opacity: float) -> None:
        """Draw either on the shelf or on the nearest surface."""
        if self.batch is None:
            super().line(name, a, b, width, opacity)
        elif (power := self.alpha * opacity) >= DARK:
            self.batch.line(a, b, width, opacity=power)

    def point(
        self: Self, name: str, v: Point3, radius: float, opacity: float, halo: float = 0.0
    ) -> None:
        """Attach the light and its halo to the same depth."""
        if self.batch is None:
            super().point(name, v, radius, opacity, halo)
        elif (power := self.alpha * opacity) >= DARK:
            self.batch.point(v, radius, opacity=power, halo=halo)

    def star(self: Self, name: str, v: Point3, radius: float, opacity: float) -> None:
        """Add a flaring highlight."""
        if self.batch is None:
            super().star(name, v, radius, opacity)
        elif (power := self.alpha * opacity) >= DARK:
            self.batch.star(v, radius, opacity=power)

    def face(self: Self, name: str, corners: Quad, tone: float, depth_bias: float = 0.0) -> None:
        """Clip the flat coastline directly. Leave solid panels in world coordinates."""
        if self.batch is not None:
            self.batch.quad(corners, level=self.alpha * tone, depth_bias=depth_bias)
            return
        points = tuple(view_point(self.view, p) for p in corners)
        previous = points[-1]
        visible = []
        for p in points:
            if (previous[2] < NEAR) != (p[2] < NEAR):
                visible.append(mix(previous, p, (NEAR - previous[2]) / (p[2] - previous[2])))
            if p[2] >= NEAR:
                visible.append(p)
            previous = p
        if len(visible) >= 3:
            self.flush()
            focal = self.view.focal
            screen = ((640 + x * focal / z, 360 - y * focal / z) for x, y, z in visible)
            self.frame.face(name, screen, level=self.alpha * tone)
