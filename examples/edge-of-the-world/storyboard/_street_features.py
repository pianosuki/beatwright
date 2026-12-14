"""Select visible street strokes and decals under the scene's sprite budget."""

from __future__ import annotations

from dataclasses import dataclass
from math import exp, hypot, sqrt
from typing import TYPE_CHECKING, Self

from film.brush import noise
from film.space import add, ease, scale

from .project import Plot, view

if TYPE_CHECKING:
    from film.space import Point3
    from geomotif.spatial import CameraPose

_ZERO = (0.0, 0.0, 0.0)
_LIMIT = 1370


def _intersects(cam: CameraPose, a: Point3, b: Point3) -> bool:
    def bounds(point: Point3) -> tuple[float, float, float, float, float]:
        x, y, z = view(cam, point)
        fx, fy = cam.focal * x, cam.focal * y
        return z - 0.16, 646 * z - fx, 646 * z + fx, 366 * z - fy, 366 * z + fy

    lo, hi = 0.0, 1.0
    for start, end in zip(bounds(a), bounds(b), strict=True):
        if start < 0:
            if end < 0:
                return False
            lo = max(lo, start / (start - end))
        if end < 0:
            hi = min(hi, start / (start - end))
    return lo <= hi


def _priority(feature: int) -> float:
    if feature >= 32000:
        return 4.0
    if 30000 <= feature < 31000:
        stroke = (feature - 30000) % 8
        if stroke == 0:
            return 4.0
        return 0.64 if stroke == 1 else 0.41
    if 2000 <= feature < 4000 or (1000 <= feature < 2000 and feature % 10):
        return 0.78
    if feature < 1000 or 31000 <= feature < 32000:
        return 0.48
    return 0.28


@dataclass(frozen=True, slots=True)
class _Feature:
    plot: Plot
    id: int
    texture: str | None
    a: Point3
    b: Point3
    v: Point3
    width: float
    ink: float
    rank: float
    projected: bool

    def draw(self: Self, cutoff: float) -> None:
        ink = self.ink * ease(cutoff, cutoff + 0.07, self.rank)
        if ink < 0.004:
            return
        if self.texture is None:
            self.plot.line(self.id, self.a, self.b, self.width, ink)
        elif self.projected:
            x, y, angle = self.a
            width, height, _ = self.b
            self.plot.screen(self.id, self.texture, x, y, width, height, angle, ink)
        else:
            self.plot.stamp(self.id, self.texture, self.a, self.b, self.v, ink)


@dataclass(frozen=True, slots=True)
class StreetPlot:
    """Queue strokes and decals while allowing solid faces to draw immediately."""

    world: Plot
    features: list[_Feature]

    @property
    def cam(self: Self) -> CameraPose:
        """Return the camera shared by the budget and the final projection."""
        return self.world.cam

    def depth(self: Self, point: Point3) -> float:
        """Return the point's view depth for fog and visibility tests."""
        return view(self.cam, point)[2]

    def _add(
        self: Self,
        feature: int,
        texture: str | None,
        a: Point3,
        b: Point3,
        v: Point3,
        width: float,
        ink: float,
        *,
        projected: bool = False,
    ) -> None:
        ink = min(1.0, max(0.0, ink))
        opacity = ink * self.world.alpha
        if opacity < 0.005:
            return
        depth = 30.0 if projected else max(4.0, self.depth(a if texture else scale(add(a, b), 0.5)))
        rank = (
            _priority(feature)
            + 0.7 * sqrt(opacity)
            + 0.39 * exp(-depth / 145)
            + 0.035 * noise(feature)
        )
        self.features.append(
            _Feature(self.world, feature, texture, a, b, v, width, ink, rank, projected)
        )

    def stroke(self: Self, feature: int, a: Point3, b: Point3, width: float, ink: float) -> None:
        """Queue a stroke with its original endpoints if it can reach the gate."""
        if ink <= 0.004 or max(self.depth(a), self.depth(b)) <= 0.16:
            return
        ink = min(1.0, ink)
        if ink * self.world.alpha > 0.005 and _intersects(self.cam, a, b):
            self._add(feature, None, a, b, _ZERO, width, ink)

    def stamp(
        self: Self, feature: int, texture: str, a: Point3, u: Point3, v: Point3, ink: float
    ) -> None:
        """Queue a decal if either diagonal intersects the gate."""
        if ink * self.world.alpha > 0.005 and (
            _intersects(self.cam, add(add(a, u, -1), v, -1), add(add(a, u), v))
            or _intersects(self.cam, add(add(a, u, -1), v), add(add(a, u), v, -1))
        ):
            self._add(feature, texture, a, u, v, 0, ink)

    def screen(
        self: Self,
        feature: int,
        texture: str,
        x: float,
        y: float,
        width: float,
        height: float,
        angle: float,
        ink: float,
    ) -> None:
        """Queue a projected sprite whose bounding circle overlaps the gate."""
        r = 0.5 * hypot(width, height)
        if x + r >= 0 and x - r <= 1280 and y + r >= 0 and y - r <= 720:
            self._add(
                feature, texture, (x, y, angle), (width, height, 0), _ZERO, 0, ink, projected=True
            )

    def flush(self: Self) -> None:
        """Draw the highest-ranked features, fading those nearest the budget cutoff."""
        self.features.sort(key=lambda feature: (-feature.rank, feature.id))
        cutoff = self.features[_LIMIT].rank if len(self.features) > _LIMIT else 0.0
        for feature in self.features[:_LIMIT]:
            feature.draw(cutoff)
