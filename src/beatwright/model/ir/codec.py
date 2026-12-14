"""Strict, bounded JSON interchange for the internal curve document."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, fields
from fractions import Fraction
from typing import Self

from beatwright.model import JsonObject
from beatwright.model.curves import (
    Angle,
    Color,
    ColorSpace,
    Curve,
    Ease,
    Scalar,
    SourceSpan,
    Step,
    Tween,
    Vec2,
)
from beatwright.model.curves.values import Value
from beatwright.model.ir.curves import (
    AUTHOR_SCHEMA_VERSION,
    SEMANTIC_PROFILE,
    CurveDocument,
    CurveEntry,
    SourceFrame,
)
from beatwright.model.temporal import ClockDomain, Unit

SCHEMA = "beatwright.curve_document"
_INTEGER = re.compile(r"(?:0|-[1-9][0-9]*|[1-9][0-9]*)\Z", re.ASCII)


class _JSONInteger(str):
    """Keep numeric tokens distinct from exact strings until their type is known."""


class WireError(ValueError):
    """Invalid, unsupported or over-budget curve interchange data."""


@dataclass(frozen=True, slots=True)
class WireLimits:
    """Limit curve document size, record counts, and literal lengths."""

    max_bytes: int = 8_000_000
    max_domains: int = 10_000
    max_curves: int = 10_000
    max_segments: int = 100_000
    max_context_depth: int = 64
    max_text_bytes: int = 4096
    max_integer_bits: int = 4096

    def __post_init__(self: Self) -> None:
        if any(
            type(getattr(self, f.name)) is not int or getattr(self, f.name) < 1
            for f in fields(self)
        ):
            raise ValueError("Wire limits must be positive integers")


DEFAULT_LIMITS = WireLimits()


def _object(value: object, names: str) -> JsonObject:
    if type(value) is not dict or set(value) != set(names.split()):
        raise WireError(f"Expected exactly the object fields {names}")
    return value


def _array(value: object, limit: int) -> list[object]:
    if type(value) is not list or len(value) > limit:
        raise WireError("Expected an array within its declared wire budget")
    return value


def _text(value: object, limits: WireLimits) -> str:
    if type(value) is not str:
        raise WireError("Expected UTF-8 text")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError as error:
        raise WireError("Text must contain valid Unicode scalar values") from error
    if size > limits.max_text_bytes:
        raise WireError("Text exceeds the wire byte budget")
    return value


def _integer_text(value: int, limits: WireLimits) -> str:
    if type(value) is not int or value.bit_length() > limits.max_integer_bits:
        raise WireError("Integer exceeds the wire bit budget")
    # At most 617 digits, below Python's smallest configurable decimal limit.
    if value.bit_length() <= 2048:
        return str(value)
    sign, remaining = ("-", -value) if value < 0 else ("", value)
    chunks = []
    while remaining:
        remaining, chunk = divmod(remaining, 1_000_000_000)
        chunks.append(chunk)
    return sign + str(chunks[-1]) + "".join(f"{chunk:09d}" for chunk in reversed(chunks[:-1]))


def _integer(value: object, limits: WireLimits) -> int:
    # Bound work before regex and conversion. The loose decimal upper bound is safe.
    if type(value) is not str or len(value) > limits.max_integer_bits + 1:
        raise WireError("Expected a bounded canonical decimal integer string")
    if not _INTEGER.fullmatch(value):
        raise WireError("Expected a canonical decimal integer string")
    digits = value.removeprefix("-")
    result = 0
    for start in range(0, len(digits), 9):
        chunk = digits[start : start + 9]
        result = result * 10 ** len(chunk) + int(chunk)
        if result.bit_length() > limits.max_integer_bits:
            raise WireError("Integer exceeds the wire bit budget")
    return -result if value.startswith("-") else result


def _rational_data(value: Fraction, limits: WireLimits) -> dict[str, str]:
    return {
        "numerator": _integer_text(value.numerator, limits),
        "denominator": _integer_text(value.denominator, limits),
    }


def _rational(value: object, limits: WireLimits) -> Fraction:
    value = _object(value, "numerator denominator")
    numerator = _integer(value["numerator"], limits)
    denominator = _integer(value["denominator"], limits)
    if denominator <= 0 or math.gcd(numerator, denominator) != 1:
        raise WireError("Rational components must be reduced with a positive denominator")
    return Fraction(numerator, denominator)


def _span_data(span: SourceSpan | None, limits: WireLimits) -> dict[str, str | None] | None:
    if span is None:
        return None
    return {
        "path": _text(span.path, limits),
        "line": _integer_text(span.line, limits),
        "column": None if span.column is None else _integer_text(span.column, limits),
    }


def _span(value: object, limits: WireLimits) -> SourceSpan | None:
    if value is None:
        return None
    value = _object(value, "path line column")
    return SourceSpan(
        _text(value["path"], limits),
        _integer(value["line"], limits),
        None if value["column"] is None else _integer(value["column"], limits),
    )


def _value_data(value: Value) -> JsonObject:
    match value:
        case Scalar(value=v):
            return {"type": "scalar", "value": v}
        case Vec2(x=x, y=y):
            return {"type": "vec2", "x": x, "y": y}
        case Angle(radians=v):
            return {"type": "angle", "radians": v}
        case Color(r=r, g=g, b=b, a=a, space=space):
            return {"type": "color", "r": r, "g": g, "b": b, "a": a, "space": space.value}
    raise WireError("Unsupported curve value")


def _value(value: object) -> Value:
    if type(value) is not dict:
        raise WireError("Expected a tagged curve value")
    match value.get("type"):
        case "scalar":
            _object(value, "type value")
            return Scalar(_number(value["value"]))
        case "vec2":
            _object(value, "type x y")
            return Vec2(_number(value["x"]), _number(value["y"]))
        case "angle":
            _object(value, "type radians")
            return Angle(_number(value["radians"]))
        case "color":
            _object(value, "type r g b a space")
            return Color(
                _number(value["r"]),
                _number(value["g"]),
                _number(value["b"]),
                _number(value["a"]),
                ColorSpace(value["space"]),
            )
    raise WireError("Unsupported curve value tag. Upgrade or migrate explicitly")


def _segment_data(segment: Step[Value] | Tween[Value], limits: WireLimits) -> JsonObject:
    data = {
        "start": _rational_data(segment.start.value, limits),
        "source": _span_data(segment.source, limits),
    }
    if isinstance(segment, Step):
        return {**data, "op": "step_v1", "value": _value_data(segment.value)}
    return {
        **data,
        "op": "tween_v1",
        "end": _rational_data(segment.end.value, limits),
        "from": _value_data(segment.from_value),
        "to": _value_data(segment.to_value),
        "ease": segment.ease.value,
    }


def _segment(value: object, domain: ClockDomain, limits: WireLimits) -> Step[Value] | Tween[Value]:
    if type(value) is not dict:
        raise WireError("Expected a tagged segment")
    match value.get("op"):
        case "step_v1":
            _object(value, "op start value source")
            return Step(
                domain.at(_rational(value["start"], limits)),
                _value(value["value"]),
                _span(value["source"], limits),
            )
        case "tween_v1":
            _object(value, "op start end from to ease source")
            return Tween(
                domain.at(_rational(value["start"], limits)),
                domain.at(_rational(value["end"], limits)),
                _value(value["from"]),
                _value(value["to"]),
                Ease(value["ease"]),
                _span(value["source"], limits),
            )
    raise WireError("Unsupported segment operation. Upgrade or migrate explicitly")


def dumps(document: CurveDocument, *, limits: WireLimits = DEFAULT_LIMITS) -> str:
    """Canonical bytes identify this whole document, including order and provenance."""
    if type(document) is not CurveDocument or type(limits) is not WireLimits:
        raise TypeError("Serialization requires CurveDocument and WireLimits")
    data = _document_data(document, limits)
    result = json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    if len(result.encode("utf-8")) > limits.max_bytes:
        raise WireError("Document exceeds wire byte budget")
    return result


def _document_data(document: CurveDocument, limits: WireLimits) -> JsonObject:
    if len(document.domains) > limits.max_domains or len(document.curves) > limits.max_curves:
        raise WireError("Document inventory exceeds wire budget")
    if sum(len(entry.definition.segments) for entry in document.curves) > limits.max_segments:
        raise WireError("Document segments exceed wire budget")
    curves = []
    for entry in document.curves:
        if len(entry.context) > limits.max_context_depth:
            raise WireError("Source context exceeds wire depth budget")
        curves.append(
            {
                "id": _text(entry.id, limits),
                "domain": _text(entry.definition.domain.id, limits),
                "default": _value_data(entry.definition.default),
                "segments": [
                    _segment_data(segment, limits) for segment in entry.definition.segments
                ],
                "context": [
                    {"label": _text(f.label, limits), "source": _span_data(f.source, limits)}
                    for f in entry.context
                ],
            }
        )
    data = {
        "schema": SCHEMA,
        "schema_version": AUTHOR_SCHEMA_VERSION,
        "semantic_profile": SEMANTIC_PROFILE,
        "id": _text(document.id, limits),
        "domains": [{"id": _text(d.id, limits), "unit": d.unit.value} for d in document.domains],
        "curves": curves,
    }
    return data


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise WireError("Duplicate JSON object key")
        result[key] = value
    return result


def _number(value: object) -> float:
    # Browsers may expand f64 exponent notation into integer tokens. They remain
    # f64 values here. Exact integer fields require actual JSON strings.
    if isinstance(value, _JSONInteger):
        return _json_float(value)
    if isinstance(value, bool) or not isinstance(value, float):
        raise WireError("Expected a finite JSON number")
    return value


def _json_float(value: str) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise WireError("JSON floating values must be finite")
    return result


def _constant(value: str) -> None:
    raise WireError("JSON nonfinite constants are unsupported")


def loads(payload: str | bytes, *, limits: WireLimits = DEFAULT_LIMITS) -> CurveDocument:
    """Decode and validate a bounded curve document from UTF-8 JSON."""
    if type(payload) not in (str, bytes) or type(limits) is not WireLimits:
        raise TypeError("Loading requires UTF-8 text/bytes and WireLimits")
    try:
        raw = payload.encode("utf-8") if isinstance(payload, str) else payload
        if len(raw) > limits.max_bytes:
            raise WireError("Document exceeds wire byte budget")
        data = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_pairs,
            parse_int=_JSONInteger,
            parse_float=_json_float,
            parse_constant=_constant,
        )
        return _document_from_data(data, limits)
    except WireError:
        raise
    except (ValueError, TypeError, OverflowError, RecursionError) as error:
        raise WireError("Invalid curve document: " + str(error)) from error


def _document_from_data(data: JsonObject, limits: WireLimits) -> CurveDocument:
    data = _object(data, "schema schema_version semantic_profile id domains curves")
    if (
        data["schema"] != SCHEMA
        or type(data["schema_version"]) is not _JSONInteger
        or data["schema_version"] != str(AUTHOR_SCHEMA_VERSION)
    ):
        raise WireError("Unsupported author schema. Upgrade or migrate explicitly")
    if data["semantic_profile"] != SEMANTIC_PROFILE:
        raise WireError("Unsupported semantic profile. Upgrade or migrate explicitly")
    domains = []
    registry = {}
    for item in _array(data["domains"], limits.max_domains):
        item = _object(item, "id unit")
        domain = ClockDomain(_text(item["id"], limits), Unit(item["unit"]))
        if domain.id in registry:
            raise WireError("Duplicate clock domain declaration")
        registry[domain.id] = domain
        domains.append(domain)
    curves = []
    remaining = limits.max_segments
    for item in _array(data["curves"], limits.max_curves):
        item = _object(item, "id domain default segments context")
        domain_id = _text(item["domain"], limits)
        if domain_id not in registry:
            raise WireError("Unresolved clock domain reference")
        domain = registry[domain_id]
        segments = _array(item["segments"], remaining)
        remaining -= len(segments)
        context = []
        for frame in _array(item["context"], limits.max_context_depth):
            frame = _object(frame, "label source")
            source = _span(frame["source"], limits)
            if source is None:
                raise WireError("Context frames require a source span")
            context.append(SourceFrame(_text(frame["label"], limits), source))
        curves.append(
            CurveEntry(
                _text(item["id"], limits),
                Curve(
                    domain,
                    _value(item["default"]),
                    tuple(_segment(s, domain, limits) for s in segments),
                ),
                tuple(context),
            )
        )
    return CurveDocument(_text(data["id"], limits), tuple(domains), tuple(curves))


def fingerprint(document: CurveDocument, *, limits: WireLimits = DEFAULT_LIMITS) -> str:
    """Hash the canonical UTF-8 curve document."""
    return hashlib.sha256(dumps(document, limits=limits).encode("utf-8")).hexdigest()
