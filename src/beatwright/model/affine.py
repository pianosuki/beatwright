"""Immutable checked binary64 affine geometry in logical screen coordinates."""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from typing import Self

from beatwright.model.curves.values import Vec2, number


class AffineError(ArithmeticError):
    """A nonfinite, singular, or ill-conditioned affine operation."""

    def __init__(self: Self, code: str, operation: str, detail: str) -> None:
        self.code, self.operation, self.detail = code, operation, detail
        super().__init__(f"{operation}: {code}: {detail}")


def _finite(value: float, operation: str, detail: str) -> float:
    if not math.isfinite(value):
        raise AffineError("nonfinite_result", operation, detail)
    return value


def _pair(value: tuple[float, float] | Vec2, name: str) -> tuple[float, float]:
    if isinstance(value, Vec2):
        return value.x, value.y
    if type(value) is not tuple or len(value) != 2:
        raise TypeError(f"{name} must be a Vec2 or two-number tuple")
    return number(value[0], f"{name} x"), number(value[1], f"{name} y")


def _dot(a: float, x: float, b: float, y: float, op: str) -> float:
    first = _finite(a * x, op, "first product overflowed")
    second = _finite(b * y, op, "second product overflowed")
    return _finite(first + second, op, "sum overflowed")


@dataclass(frozen=True, slots=True)
class Affine:
    """Matrix [[a,c,tx],[b,d,ty],[0,0,1]], acting on column vectors."""

    a: float
    b: float
    c: float
    d: float
    tx: float
    ty: float

    def __post_init__(self: Self) -> None:
        for field in ("a", "b", "c", "d", "tx", "ty"):
            object.__setattr__(self, field, number(getattr(self, field), f"Affine {field}"))

    @staticmethod
    def identity() -> Affine:
        """Create a transform that preserves coordinates."""
        return Affine(1, 0, 0, 1, 0, 0)

    @staticmethod
    def translation(x: float, y: float) -> Affine:
        """Create a translation in logical screen units."""
        return Affine(1, 0, 0, 1, x, y)

    @staticmethod
    def rotation_radians(angle: float) -> Affine:
        """Rotate clockwise in screen coordinates for a positive radian angle."""
        angle = number(angle, "rotation radians")
        cosine, sine = math.cos(angle), math.sin(angle)
        return Affine(cosine, sine, -sine, cosine, 0, 0)

    @staticmethod
    def rotation_degrees(angle: float) -> Affine:
        """Rotate clockwise in screen coordinates for a positive degree angle."""
        return Affine.rotation_radians(
            _finite(
                math.radians(number(angle, "rotation degrees")),
                "rotation_degrees",
                "radians overflowed",
            )
        )

    @staticmethod
    def scale(x: float, y: float) -> Affine:
        """Scale the two axes about the origin."""
        return Affine(x, 0, 0, y, 0, 0)

    @staticmethod
    def shear(hx: float, hy: float) -> Affine:
        """Apply the x shear first, then the y shear."""
        hx, hy = number(hx, "x shear"), number(hy, "y shear")
        return Affine(
            1,
            hy,
            hx,
            _finite(1 + _finite(hy * hx, "shear", "product overflowed"), "shear", "sum overflowed"),
            0,
            0,
        )

    @staticmethod
    def components(
        *,
        position: tuple[float, float] | Vec2 = (0, 0),
        pivot: tuple[float, float] | Vec2 = (0, 0),
        angle_radians: float = 0,
        shear: tuple[float, float] | Vec2 = (0, 0),
        scale: tuple[float, float] | Vec2 = (1, 1),
    ) -> Affine:
        """Scale, shear, and rotate about the pivot before translating."""
        px, py = _pair(position, "position")
        ox, oy = _pair(pivot, "pivot")
        hx, hy = _pair(shear, "shear")
        sx, sy = _pair(scale, "scale")
        return (
            Affine.translation(px, py)
            .compose(Affine.translation(ox, oy))
            .compose(Affine.rotation_radians(angle_radians))
            .compose(Affine.shear(hx, hy))
            .compose(Affine.scale(sx, sy))
            .compose(Affine.translation(-ox, -oy))
        )

    def compose(self: Self, child: Affine) -> Affine:
        """Apply the child transform first, then this transform."""
        if type(child) is not Affine:
            raise TypeError("compose requires Affine child")
        return Affine(
            _dot(self.a, child.a, self.c, child.b, "compose.a"),
            _dot(self.b, child.a, self.d, child.b, "compose.b"),
            _dot(self.a, child.c, self.c, child.d, "compose.c"),
            _dot(self.b, child.c, self.d, child.d, "compose.d"),
            _finite(
                _dot(self.a, child.tx, self.c, child.ty, "compose.tx") + self.tx,
                "compose.tx",
                "translation overflowed",
            ),
            _finite(
                _dot(self.b, child.tx, self.d, child.ty, "compose.ty") + self.ty,
                "compose.ty",
                "translation overflowed",
            ),
        )

    def apply_point(self: Self, x: float, y: float) -> tuple[float, float]:
        """Transform a position including translation."""
        x, y = number(x, "point x"), number(y, "point y")
        return (
            _finite(
                _dot(self.a, x, self.c, y, "apply_point.x") + self.tx,
                "apply_point.x",
                "translation overflowed",
            ),
            _finite(
                _dot(self.b, x, self.d, y, "apply_point.y") + self.ty,
                "apply_point.y",
                "translation overflowed",
            ),
        )

    def apply_vector(self: Self, x: float, y: float) -> tuple[float, float]:
        """Apply the linear part to a displacement."""
        x, y = number(x, "vector x"), number(y, "vector y")
        return _dot(self.a, x, self.c, y, "apply_vector.x"), _dot(
            self.b, x, self.d, y, "apply_vector.y"
        )

    def bounds(
        self: Self, x0: float, y0: float, x1: float, y1: float
    ) -> tuple[float, float, float, float]:
        """Return the axis-aligned bounds of the four transformed corners."""
        x0, y0, x1, y1 = (
            number(v, name)
            for v, name in zip((x0, y0, x1, y1), ("x0", "y0", "x1", "y1"), strict=True)
        )
        if x0 > x1 or y0 > y1:
            raise ValueError("bounds require x0 <= x1 and y0 <= y1")
        corners = tuple(self.apply_point(x, y) for x, y in ((x0, y0), (x0, y1), (x1, y0), (x1, y1)))
        return (
            min(x for x, _ in corners),
            min(y for _, y in corners),
            max(x for x, _ in corners),
            max(y for _, y in corners),
        )

    def mix(self: Self, other: Affine, progress: float) -> Affine:
        """Interpolate the six coefficients directly at a weight in [0, 1]."""
        if type(other) is not Affine:
            raise TypeError("mix requires Affine endpoint")
        progress = number(progress, "mix progress")
        if not 0 <= progress <= 1:
            raise ValueError("mix progress must be in [0,1]")
        if progress == 0:
            return self
        if progress == 1:
            return other

        def coefficient(name: str) -> float:
            a, b = getattr(self, name), getattr(other, name)
            if (a >= 0 and b >= 0) or (a <= 0 and b <= 0):
                result = a + (b - a) * progress if progress <= 0.5 else b + (a - b) * (1 - progress)
            else:
                result = a * (1 - progress) + b * progress
            return _finite(result, "mix", f"{name} overflowed")

        return Affine(*(coefficient(name) for name in ("a", "b", "c", "d", "tx", "ty")))

    def inverse(self: Self, *, minimum_rcond: float = 1e-12) -> Affine:
        """Invert the matrix if its reciprocal condition bound exceeds the threshold.

        Raises:
            AffineError: The matrix is singular, ill-conditioned, or overflows.
        """
        minimum_rcond = number(minimum_rcond, "minimum_rcond")
        if not 0 <= minimum_rcond < 1:
            raise ValueError("minimum_rcond must be in [0,1)")
        maximum = max(abs(self.a), abs(self.b), abs(self.c), abs(self.d))
        if maximum == 0:
            raise AffineError("structural_singular", "inverse", "zero linear block")
        a, b, c, d = self.a / maximum, self.b / maximum, self.c / maximum, self.d / maximum
        positive, negative = a * d, b * c
        determinant = positive - negative
        if determinant == 0:
            raise AffineError(
                "numerical_singular", "inverse", "normalized determinant rounded to zero"
            )
        norm = max(abs(a) + abs(b), abs(c) + abs(d))
        adj_norm = max(abs(d) + abs(b), abs(c) + abs(a))
        uncertainty = 8 * sys.float_info.epsilon * (abs(positive) + abs(negative)) + 8 * math.ulp(
            0.0
        )
        lower = (abs(determinant) - uncertainty) / (
            norm * adj_norm * (1 + 8 * sys.float_info.epsilon)
        )
        if lower <= minimum_rcond:
            raise AffineError(
                "ill_conditioned", "inverse", "rcond lower bound does not exceed minimum_rcond"
            )

        def entry(cofactor: float, label: str) -> float:
            quotient = _finite(cofactor / determinant, "inverse", f"{label} quotient overflowed")
            return _finite(quotient / maximum, "inverse", f"{label} coefficient overflowed")

        ia, ib, ic, id_ = entry(d, "a"), entry(-b, "b"), entry(-c, "c"), entry(a, "d")
        itx = _finite(
            -_dot(ia, self.tx, ic, self.ty, "inverse.tx"), "inverse.tx", "negation overflowed"
        )
        ity = _finite(
            -_dot(ib, self.tx, id_, self.ty, "inverse.ty"), "inverse.ty", "negation overflowed"
        )
        return Affine(ia, ib, ic, id_, itx, ity)


@dataclass(frozen=True, slots=True)
class Space:
    """A stable ID for a coordinate system."""

    id: str

    def __post_init__(self: Self) -> None:
        if (
            type(self.id) is not str
            or not self.id
            or self.id.strip() != self.id
            or any(ord(c) < 32 or 127 <= ord(c) < 160 for c in self.id)
        ):
            raise ValueError("Space id must be nonempty text without controls or surrounding space")
        try:
            self.id.encode("utf-8")
        except UnicodeEncodeError as error:
            raise ValueError("Space id must be valid UTF-8 text") from error


@dataclass(frozen=True, slots=True)
class Point:
    """A position in a specific coordinate system."""

    x: float
    y: float
    space: Space

    def __post_init__(self: Self) -> None:
        object.__setattr__(self, "x", number(self.x, "Point x"))
        object.__setattr__(self, "y", number(self.y, "Point y"))
        if type(self.space) is not Space:
            raise TypeError("Point requires Space")


@dataclass(frozen=True, slots=True)
class Vector:
    """A displacement in a specific coordinate system."""

    x: float
    y: float
    space: Space

    def __post_init__(self: Self) -> None:
        object.__setattr__(self, "x", number(self.x, "Vector x"))
        object.__setattr__(self, "y", number(self.y, "Vector y"))
        if type(self.space) is not Space:
            raise TypeError("Vector requires Space")


@dataclass(frozen=True, slots=True)
class SpaceMap:
    """An affine transform with declared source and destination spaces."""

    matrix: Affine
    source: Space
    destination: Space

    def __post_init__(self: Self) -> None:
        if (
            type(self.matrix) is not Affine
            or type(self.source) is not Space
            or type(self.destination) is not Space
        ):
            raise TypeError("SpaceMap requires Affine matrix, source Space and destination Space")

    def compose(self: Self, child: SpaceMap) -> SpaceMap:
        """Compose maps whose intermediate spaces match."""
        if type(child) is not SpaceMap:
            raise TypeError("compose requires SpaceMap child")
        if child.destination != self.source:
            raise ValueError("SpaceMap child destination must match parent source")
        return SpaceMap(self.matrix.compose(child.matrix), child.source, self.destination)

    def apply_point(self: Self, point: Point) -> Point:
        """Transform a source position into the destination space."""
        if type(point) is not Point or point.space != self.source:
            raise ValueError("Point must belong to SpaceMap source")
        return Point(*self.matrix.apply_point(point.x, point.y), self.destination)

    def apply_vector(self: Self, vector: Vector) -> Vector:
        """Transfer a source displacement using the linear part of the map."""
        if type(vector) is not Vector or vector.space != self.source:
            raise ValueError("Vector must belong to SpaceMap source")
        return Vector(*self.matrix.apply_vector(vector.x, vector.y), self.destination)

    def inverse(self: Self, *, minimum_rcond: float = 1e-12) -> SpaceMap:
        """Invert the matrix and swap its source and destination spaces."""
        return SpaceMap(
            self.matrix.inverse(minimum_rcond=minimum_rcond), self.destination, self.source
        )
