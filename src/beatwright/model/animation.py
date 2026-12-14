"""Authoring value records for time, paint curves and transforms."""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, fields, is_dataclass
from dataclasses import field as dataclass_field
from enum import StrEnum
from fractions import Fraction
from typing import Literal, Self, cast, overload

from beatwright.model.curves import Angle, Color, ColorSpace, Ease, Scalar, SourceSpan, Vec2
from beatwright.model.curves.values import number
from beatwright.model.temporal import ClockDomain, Instant, LocalInstant, Unit

Number = int | float
VectorInput = tuple[Number, Number] | list[Number]
PropertyValue = Number | VectorInput | Angle | Color
AuthorInstant = Instant | LocalInstant
_LOCAL_MS = ClockDomain("beatwright.author/local_ms", Unit.MILLISECONDS)


def _scope(value: AuthorInstant) -> str:
    if type(value) is Instant:
        return "global"
    if type(value) is LocalInstant and value.domain == _LOCAL_MS:
        return "local"
    raise TypeError("Author time requires at_ms(...) or lms(...)")


def _time(value: AuthorInstant, label: str) -> Fraction:
    try:
        _scope(value)
    except TypeError as error:
        raise TypeError(f"{label} requires at_ms(...) or lms(...)") from error
    result = value.resolve() if isinstance(value, Instant) else value.value
    if max(result.numerator.bit_length(), result.denominator.bit_length()) > 4096:
        raise ValueError(f"{label} exceeds the 4096-bit exact time limit")
    return result


def _same_scope(values: tuple[AuthorInstant, ...], label: str) -> str:
    scopes = {_scope(value) for value in values}
    if len(scopes) != 1:
        raise TypeError(f"{label} cannot mix global at_ms and local lms times")
    return scopes.pop()


_KIND_LABEL = {"scalar": "Scalar", "color": "Paint", "angle": "Rotation", "vec2": "Position"}


@overload
def _value(value: object, kind: Literal["scalar"], field: str | None = ...) -> Scalar: ...


@overload
def _value(value: object, kind: Literal["color"], field: str | None = ...) -> Color: ...


@overload
def _value(value: object, kind: Literal["angle"], field: str | None = ...) -> Angle: ...


@overload
def _value(value: object, kind: Literal["vec2"], field: str | None = ...) -> Vec2: ...


@overload
def _value(value: object, kind: str, field: str | None = ...) -> Scalar | Vec2 | Angle | Color: ...


def _value(value: object, kind: str, field: str | None = None) -> Scalar | Vec2 | Angle | Color:
    label = field if field is not None else _KIND_LABEL[kind]
    if kind == "scalar":
        return Scalar(number(value, label))
    if kind == "color":
        if type(value) is str:
            return srgb(value)
        if type(value) is not Color:
            raise TypeError(f"{label} requires an explicit Color or srgb hex input")
        return value
    if kind == "angle":
        if type(value) is not Angle:
            raise TypeError(f"{label} requires deg(...) or rad(...)")
        return value
    if (type(value) is not tuple and type(value) is not list) or len(value) != 2:
        raise TypeError(f"{label} requires a two-number tuple or list")
    return Vec2(number(value[0], f"{label} x"), number(value[1], f"{label} y"))


def _normalize(value: object) -> float | tuple[float, float] | Angle | Color:
    if type(value) is Angle or type(value) is Color:
        return value
    if type(value) in (int, float):
        return number(value, "Curve value")
    if type(value) in (tuple, list):
        vector = _value(value, "vec2")
        return vector.x, vector.y
    raise TypeError("Curve value requires a finite scalar, two-number vector, Angle or Color")


def srgb(value: str, *, alpha: Number = 1) -> Color:
    """Construct encoded-sRGB paint from a six-digit hex literal."""
    if type(value) is not str or re.fullmatch(r"#[0-9a-fA-F]{6}", value) is None:
        raise ValueError("srgb requires #rrggbb")
    red, green, blue = (int(value[i : i + 2], 16) / 255 for i in (1, 3, 5))
    return Color(red, green, blue, alpha, ColorSpace.ENCODED_SRGB)


def _check_paint(
    value: str | Color | Curve | Tween | Step, label: str, *, tint: bool = False
) -> None:
    values: list[object]
    if isinstance(value, Curve):
        values = [value.default]
        for seg in value.segments:
            values.extend(
                (seg.from_value, seg.to_value) if isinstance(seg, Tween) else (seg.value,)
            )
    else:
        values = [value]
    for endpoint in values:
        color = _value(endpoint, "color")
        if color.space is not ColorSpace.ENCODED_SRGB:
            raise ValueError(f"{label} currently requires encoded-sRGB paint")
        if tint and color.a != 1:
            raise ValueError(f"{label} tint is RGB only. Use opacity for fading")


@dataclass(frozen=True, slots=True)
class Tween:
    """Interpolate between two like-typed values over a positive interval."""

    start: AuthorInstant
    end: AuthorInstant
    from_value: PropertyValue
    to_value: PropertyValue
    ease: Ease = Ease.LINEAR
    source: SourceSpan | None = None

    def __post_init__(self: Self) -> None:
        _same_scope((self.start, self.end), "Tween")
        if _time(self.end, "Tween end") <= _time(self.start, "Tween start"):
            raise ValueError("Tween end must follow start")
        if type(self.ease) is not Ease:
            raise TypeError("Tween ease requires Ease")
        if self.source is not None and type(self.source) is not SourceSpan:
            raise TypeError("Tween source requires SourceSpan")
        for field in ("from_value", "to_value"):
            object.__setattr__(self, field, _normalize(getattr(self, field)))
        if type(self.from_value) is not type(self.to_value):
            raise TypeError("Tween endpoints require the same value type")


@dataclass(frozen=True, slots=True)
class Step:
    """Replace a property value at an exact instant."""

    at: AuthorInstant
    value: PropertyValue
    source: SourceSpan | None = None

    def __post_init__(self: Self) -> None:
        _time(self.at, "Step time")
        if self.source is not None and type(self.source) is not SourceSpan:
            raise TypeError("Step source requires SourceSpan")
        object.__setattr__(self, "value", _normalize(self.value))


@dataclass(frozen=True, slots=True)
class Curve:
    """A property default and its changes on a single clock."""

    default: PropertyValue
    segments: tuple[Tween | Step, ...] = ()

    def __post_init__(self: Self) -> None:
        segments = tuple(self.segments)
        if any(type(item) not in (Tween, Step) for item in segments):
            raise TypeError("Curve segments require tween(...) or step(...)")
        object.__setattr__(self, "default", _normalize(self.default))
        for segment in segments:
            segment_value = segment.from_value if isinstance(segment, Tween) else segment.value
            if type(segment_value) is not type(self.default):
                raise TypeError("Curve default and segments require the same value type")
        if segments:
            _same_scope(tuple(s.start if isinstance(s, Tween) else s.at for s in segments), "Curve")
        object.__setattr__(self, "segments", segments)


def _as_curve(value: object) -> object:
    """A lone segment stands for a curve that starts at that segment's value."""
    if isinstance(value, Tween):
        return Curve(value.from_value, (value,))
    if isinstance(value, Step):
        return Curve(value.value, (value,))
    return value


@dataclass(frozen=True, slots=True)
class Transform:
    """Position and affine motion, with constants or curves for each component."""

    position: VectorInput | Curve | Tween | Step = (0, 0)
    pivot: VectorInput | Curve | Tween | Step = (0, 0)
    rotation: Angle | Curve | Tween | Step = dataclass_field(default_factory=lambda: Angle(0))
    shear: VectorInput | Curve | Tween | Step = (0, 0)
    scale: VectorInput | Curve | Tween | Step = (1, 1)

    def __post_init__(self: Self) -> None:
        for name in ("position", "pivot", "rotation", "shear", "scale"):
            object.__setattr__(self, name, _as_curve(getattr(self, name)))
        for name, kind in (
            ("position", "vec2"),
            ("pivot", "vec2"),
            ("rotation", "angle"),
            ("shear", "vec2"),
            ("scale", "vec2"),
        ):
            value = getattr(self, name)
            if type(value) is Curve:
                object.__setattr__(self, name, _uniform_scale(value) if name == "scale" else value)
                _check_curve(getattr(self, name), kind, f"Transform {name}")
            elif kind == "angle":
                _value(value, kind, f"Transform {name}")
            elif name == "scale" and type(value) in (int, float):
                object.__setattr__(self, name, (float(value), float(value)))
            else:
                object.__setattr__(self, name, _pair(value, f"Transform {name}"))

    def uses_affine(self: Self) -> bool:
        """Report whether this has any transform beyond translation."""
        return any(
            type(getattr(self, name)) is Curve
            or _signature(getattr(self, name)) != _signature(default)
            for name, default in (
                ("pivot", (0.0, 0.0)),
                ("rotation", Angle(0)),
                ("shear", (0.0, 0.0)),
                ("scale", (1.0, 1.0)),
            )
        )


def _pair(value: object, field: str = "Position") -> tuple[float, float]:
    vector = _value(value, "vec2", field)
    return vector.x, vector.y


def _check_curve(value: Curve, kind: str, field: str | None = None) -> None:
    label = field if field is not None else _KIND_LABEL[kind]
    _value(value.default, kind, label)
    for segment in value.segments:
        values = (
            (segment.from_value, segment.to_value)
            if isinstance(segment, Tween)
            else (segment.value,)
        )
        for endpoint in values:
            _value(endpoint, kind, label)
        if kind == "scalar" and any(
            not 0 <= cast("Scalar", _value(v, kind)).value <= 1 for v in values
        ):
            raise ValueError(f"{label} curve endpoints must be in [0,1]")
    if kind == "scalar" and not 0 <= cast("Scalar", _value(value.default, kind)).value <= 1:
        raise ValueError(f"{label} curve default must be in [0,1]")


def _uniform_scale(value: Curve) -> Curve:
    """Widen a scalar scale curve to the uniform pair the evaluator reads."""
    if type(value.default) not in (int, float):
        return value

    def widen(endpoint: object) -> tuple[float, float]:
        scalar = float(endpoint)  # type: ignore[arg-type]
        return scalar, scalar

    segments = tuple(
        (
            Tween(
                segment.start,
                segment.end,
                widen(segment.from_value),
                widen(segment.to_value),
                segment.ease,
                segment.source,
            )
            if isinstance(segment, Tween)
            else Step(segment.at, widen(segment.value), segment.source)
        )
        for segment in value.segments
    )
    return Curve(widen(value.default), segments)


def _signature(value: object) -> object:
    """Content identity preserves typed binary64 bits, including signed zero."""
    if type(value) is float:
        return {"f64": struct.pack(">d", value).hex()}
    if type(value) is Fraction:
        return {"rational": [hex(value.numerator), hex(value.denominator)]}
    if isinstance(value, StrEnum):
        return value.value
    if type(value) is tuple or type(value) is list:
        return [_signature(item) for item in value]
    if is_dataclass(value) and not isinstance(value, type):
        return {
            "type": type(value).__name__,
            "fields": {
                f.name: _signature(getattr(value, f.name))
                for f in fields(value)
                if not (
                    f.name in {"tint", "ink", "isolation", "compositing_profile", "reference"}
                    and getattr(value, f.name) is None
                )
            },
        }
    return value
