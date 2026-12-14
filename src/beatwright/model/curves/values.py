"""Immutable f64 value tags for the internal v2 curve contract."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum
from typing import Self


def number(value: object, name: str) -> float:
    """Require a plain int or float representable as a finite binary64 value."""
    if type(value) is not int and type(value) is not float:
        raise TypeError(f"{name} must be a finite number, excluding booleans")
    try:
        result = float(value)
    except OverflowError as error:
        raise ValueError(f"{name} must fit a finite f64") from error
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


@dataclass(frozen=True, slots=True)
class Scalar:
    """A finite scalar channel."""

    value: float

    def __post_init__(self: Self) -> None:
        object.__setattr__(self, "value", number(self.value, "Scalar"))


@dataclass(frozen=True, slots=True)
class Vec2:
    """Two finite coordinates interpolated together."""

    x: float
    y: float

    def __post_init__(self: Self) -> None:
        object.__setattr__(self, "x", number(self.x, "Vector x"))
        object.__setattr__(self, "y", number(self.y, "Vector y"))


@dataclass(frozen=True, slots=True)
class Angle:
    """Rotation in radians, retaining any full turns."""

    radians: float

    def __post_init__(self: Self) -> None:
        object.__setattr__(self, "radians", number(self.radians, "Angle radians"))


def rad(value: float) -> Angle:
    """Create a rotation from radians."""
    return Angle(value)


def deg(value: float) -> Angle:
    """Convert degrees to a rotation without wrapping full turns."""
    return Angle(math.radians(number(value, "Angle degrees")))


class ColorSpace(StrEnum):
    """Interpret RGB channels as linear-light or encoded sRGB values."""

    LINEAR_SRGB = "linear_srgb"
    ENCODED_SRGB = "encoded_srgb"


@dataclass(frozen=True, slots=True)
class Color:
    """Straight RGBA channels in [0, 1] with an explicit RGB color space."""

    r: float
    g: float
    b: float
    a: float
    space: ColorSpace

    def __post_init__(self: Self) -> None:
        if not isinstance(self.space, ColorSpace):
            raise TypeError("Color requires an explicit ColorSpace")
        for channel in ("r", "g", "b", "a"):
            value = number(getattr(self, channel), f"Color {channel}")
            if not 0 <= value <= 1:
                raise ValueError(
                    "Color channels must be in [0,1]. Values outside that range are rejected without clipping"
                )
            object.__setattr__(self, channel, value)


Value = Scalar | Vec2 | Angle | Color


def checked(value: Value) -> Value:
    """Reject values without a recognized curve value tag."""
    if type(value) not in (Scalar, Vec2, Angle, Color):
        raise TypeError("Curve values must be explicitly Scalar, Vec2, Angle or Color")
    return value


def compatible(first: Value, second: Value) -> None:
    """Require matching curve value tags and, for colors, matching RGB spaces."""
    checked(first)
    checked(second)
    if type(first) is not type(second):
        raise TypeError("Curve values must have the same value type")
    if isinstance(first, Color) and isinstance(second, Color) and first.space is not second.space:
        raise TypeError("Color interpolation requires the same explicit color space")


def interpolate(first: Value, second: Value, weights: tuple[float, float]) -> Value:
    """Bounded convex interpolation avoids overflowing the endpoint difference."""
    if first == second:
        return first
    left, right = weights
    if left == 1 and right == 0:
        return first
    if left == 0 and right == 1:
        return second

    def mix(a: float, b: float) -> float:
        if (a >= 0 and b >= 0) or (a <= 0 and b <= 0):
            result = a + (b - a) * right if right <= left else b + (a - b) * left
        else:
            result = a * left + b * right
        if not math.isfinite(result):
            raise ArithmeticError("Curve interpolation produced a nonfinite f64")
        return result

    if isinstance(first, Scalar) and isinstance(second, Scalar):
        return Scalar(mix(first.value, second.value))
    if isinstance(first, Vec2) and isinstance(second, Vec2):
        return Vec2(mix(first.x, second.x), mix(first.y, second.y))
    if isinstance(first, Angle) and isinstance(second, Angle):
        return Angle(mix(first.radians, second.radians))
    if isinstance(first, Color) and isinstance(second, Color):
        return Color(
            mix(first.r, second.r),
            mix(first.g, second.g),
            mix(first.b, second.b),
            mix(first.a, second.a),
            first.space,
        )
    raise TypeError("Incompatible prepared interpolation values")
