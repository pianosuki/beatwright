from __future__ import annotations

import json
import math
import sys
from dataclasses import FrozenInstanceError, replace
from fractions import Fraction

import pytest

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
from beatwright.model.ir import (
    PREPARED_FORMAT_VERSION,
    CurveDocument,
    CurveEntry,
    DocumentArithmeticError,
    DocumentConflict,
    SourceFrame,
    WireError,
    WireLimits,
    dumps,
    fingerprint,
    loads,
)
from beatwright.model.temporal import ClockDomain, Side, Unit


def document() -> CurveDocument:
    local = ClockDomain("歌/原曲", Unit.MILLISECONDS)
    source = SourceSpan("scenes/歌.py", 2**60 + 1, 2**54 + 3)
    curve = Curve(
        local,
        Scalar(0),
        (
            Step(local.at(2**60 + 1), Scalar(7), source),
            Tween(
                local.at(Fraction(1, 3)),
                local.at(Fraction(2, 3)),
                Scalar(0),
                Scalar(1),
                Ease.OUT_QUAD,
                SourceSpan("helpers/title.py", 11),
            ),
        ),
    )
    return CurveDocument(
        "歌",
        (local,),
        (CurveEntry("verse/title/opacity", curve, (SourceFrame("verse/title", source),)),),
    )


def wire() -> JsonObject:
    return json.loads(dumps(document()))


def test_exact_portable_roundtrip_and_authored_mapping() -> None:
    original = document()
    encoded = dumps(original)
    restored = loads(encoded.encode("utf-8"))
    assert restored == original
    assert dumps(restored) == encoded
    assert fingerprint(restored) == fingerprint(original)
    data = json.loads(encoded)
    assert data["curves"][0]["segments"][0]["start"]["numerator"] == str(2**60 + 1)
    assert data["curves"][0]["segments"][0]["source"]["line"] == str(2**60 + 1)
    assert restored.curves[0].definition.domain is restored.domains[0]
    prepared = restored.prepare()
    entry = prepared.get("verse/title/opacity")
    assert prepared.format_version == PREPARED_FORMAT_VERSION
    assert entry.author is restored.curves[0]
    assert entry.author_ordinals == (1, 0)
    assert entry.curve.segments[0] is restored.curves[0].definition.segments[1]
    assert entry.at(restored.domains[0].at(Fraction(1, 2))) == Scalar(0.75)
    assert entry.at(restored.domains[0].at(2**60 + 1), side=Side.LEFT) == Scalar(1)
    assert entry.at(restored.domains[0].at(2**60 + 1)) == Scalar(7)
    with pytest.raises(KeyError):
        prepared.get("missing")


@pytest.mark.parametrize(
    "value",
    [
        Scalar(-0.0),
        Vec2(1e308, -1e308),
        Angle(-math.pi),
        Color(1, 0, 0.5, 0.25, ColorSpace.LINEAR_SRGB),
        Color(0, 1, 0.5, 1, ColorSpace.ENCODED_SRGB),
    ],
)
def test_all_value_tags_and_units(value: Angle | Color | Scalar | Vec2) -> None:
    domain = ClockDomain("local", Unit.QUARTERS)
    original = CurveDocument(
        "doc",
        (domain,),
        (CurveEntry("value", Curve(domain, value, (Step(domain.at(-2), value),))),),
    )
    restored = loads(dumps(original))
    assert restored == original
    if isinstance(value, Scalar):
        assert math.copysign(1, restored.curves[0].definition.default.value) == -1


def test_identity_is_independent_of_source_order_and_provenance() -> None:
    original = document()
    entry = original.curves[0]
    other = CurveEntry("unrelated", Curve(original.domains[0], Scalar(99)))
    extended = replace(original, curves=(other, replace(entry, context=())))
    assert extended.prepare().get(entry.id).at(original.domains[0].at(1)) == Scalar(1)
    assert extended.curves[1].id == entry.id
    assert fingerprint(extended) != fingerprint(original)


@pytest.mark.parametrize(
    "number,token",
    [
        (1e16, "10000000000000000"),
        (-1e16, "-10000000000000000"),
        (1e20, "100000000000000000000"),
        (-0.0, "-0"),
    ],
)
def test_browser_numeric_spelling_remains_f64_in_value_fields(number: float, token: str) -> None:
    original = document()
    entry = replace(original.curves[0], definition=Curve(original.domains[0], Scalar(number)))
    encoded = dumps(replace(original, curves=(entry,)))
    encoded = encoded.replace(json.dumps(number), token)
    restored = loads(encoded)
    actual = restored.curves[0].definition.default.value
    assert actual == number
    assert math.copysign(1, actual) == math.copysign(1, number)


def test_numeric_tokens_do_not_masquerade_as_exact_strings() -> None:
    encoded = dumps(document())
    for field in ('"line":"1152921504606846977"', '"numerator":"1152921504606846977"'):
        modified = encoded.replace(
            field, field.replace('"1152921504606846977"', "1152921504606846977")
        )
        with pytest.raises(WireError):
            loads(modified)


def test_duplicate_nested_keys_and_large_invalid_metadata() -> None:
    encoded = dumps(document())
    with pytest.raises(WireError, match="Duplicate JSON"):
        loads(encoded.replace('"type":"scalar"', '"type":"scalar","type":"scalar"', 1))
    with pytest.raises(WireError, match="schema"):
        loads(encoded.replace('"schema_version":1', '"schema_version":' + "9" * 5000))


def test_input_sequences_are_frozen() -> None:
    original = document()
    domains, entries, frames = (
        list(original.domains),
        list(original.curves),
        list(original.curves[0].context),
    )
    entry = replace(entries[0], context=frames)
    copied = CurveDocument("doc", domains, [entry])
    domains.clear()
    entries.clear()
    frames.clear()
    assert len(copied.domains) == len(copied.curves) == len(copied.curves[0].context) == 1
    with pytest.raises(FrozenInstanceError):
        copied.curves = ()


@pytest.mark.parametrize(
    "kind",
    [
        "duplicate_domain",
        "contradict_domain",
        "undeclared",
        "duplicate_curve",
        "wrong_curve_domain",
    ],
)
def test_registry_rejections(kind: str) -> None:
    original = document()
    d = original.domains[0]
    domains, entries = original.domains, original.curves
    if kind == "duplicate_domain":
        domains = (d, d)
    elif kind == "contradict_domain":
        domains = (d, ClockDomain(d.id, Unit.QUARTERS))
    elif kind == "undeclared":
        domains = ()
    elif kind == "duplicate_curve":
        entries = entries * 2
    else:
        domains = (ClockDomain(d.id, Unit.QUARTERS),)
    with pytest.raises(ValueError):
        CurveDocument("doc", domains, entries)


@pytest.mark.parametrize(
    "kind",
    [
        "field",
        "version",
        "version_bool",
        "profile",
        "schema",
        "op",
        "ease",
        "value_tag",
        "value_bool",
        "domain_ref",
        "duplicate_domain",
        "duplicate_curve",
        "span_number",
        "unit",
        "extra_segment",
        "null_frame",
    ],
)
def test_strict_wire_rejections(kind: str) -> None:
    data = wire()
    entry = data["curves"][0]
    segment = entry["segments"][0]
    match kind:
        case "field":
            data["future"] = True
        case "version":
            data["schema_version"] = 2
        case "version_bool":
            data["schema_version"] = True
        case "profile":
            data["semantic_profile"] = "legacy_scene_v1"
        case "schema":
            data["schema"] = "scene"
        case "op":
            segment["op"] = "step_v99"
        case "ease":
            entry["segments"][1]["ease"] = "linear_v99"
        case "value_tag":
            entry["default"]["type"] = "path"
        case "value_bool":
            entry["default"]["value"] = True
        case "domain_ref":
            entry["domain"] = "missing"
        case "duplicate_domain":
            data["domains"] *= 2
        case "duplicate_curve":
            data["curves"] *= 2
        case "span_number":
            segment["source"]["line"] = 7
        case "unit":
            data["domains"][0]["unit"] = "pulses"
        case "extra_segment":
            segment["priority"] = 3
        case "null_frame":
            entry["context"][0]["source"] = None
    with pytest.raises(WireError):
        loads(json.dumps(data))


@pytest.mark.parametrize(
    "numerator,denominator",
    [
        ("01", "1"),
        ("-0", "1"),
        ("+1", "1"),
        ("\uff11", "1"),
        ("1", "0"),
        ("1", "-1"),
        ("2", "4"),
        ("0", "2"),
        (True, "1"),
        ("1.0", "1"),
    ],
)
def test_rational_wire_is_canonical(numerator: bool | str, denominator: str) -> None:
    data = wire()
    data["curves"][0]["segments"][0]["start"] = {"numerator": numerator, "denominator": denominator}
    with pytest.raises(WireError):
        loads(json.dumps(data))


@pytest.mark.parametrize(
    "payload",
    [
        '{"id":1,"id":2}',
        '{"a":NaN}',
        '{"a":Infinity}',
        '{"a":1e9999}',
        '{"a":9007199254740993}',
        '{"a":' + "9" * 5000 + "}",
        "[",
        '"\\ud800"',
        b"\xff",
        "[" * 2000 + "]" * 2000,
    ],
)
def test_invalid_json_and_unicode_are_refused(payload: bytes | str) -> None:
    with pytest.raises(WireError):
        loads(payload)


def test_wire_admission_is_distinct_from_exact_math_and_global_digit_setting() -> None:
    setting = sys.get_int_max_str_digits()
    domain = ClockDomain("local", Unit.MILLISECONDS)
    huge = 10**5000
    curve = Curve(
        domain,
        Scalar(0),
        (Step(domain.at(Fraction(1, huge)), Scalar(1), SourceSpan("a.py", huge, huge)),),
    )
    original = CurveDocument("huge", (domain,), (CurveEntry("curve", curve),))
    with pytest.raises(WireError, match="bit budget"):
        dumps(original)
    limits = WireLimits(max_integer_bits=20_000)
    assert loads(dumps(original, limits=limits), limits=limits) == original
    assert sys.get_int_max_str_digits() == setting


@pytest.mark.parametrize(
    "limit",
    [
        "max_bytes",
        "max_text_bytes",
        "max_integer_bits",
        "max_context_depth",
        "max_segments",
        "max_domains",
        "max_curves",
    ],
)
def test_wire_budgets_apply_in_both_directions(limit: str) -> None:
    original = document()
    if limit == "max_domains":
        original = replace(
            original, domains=(*original.domains, ClockDomain("extra", Unit.QUARTERS))
        )
    if limit == "max_curves":
        original = replace(
            original,
            curves=(*original.curves, CurveEntry("extra", Curve(original.domains[0], Scalar(0)))),
        )
    if limit == "max_context_depth":
        original = replace(
            original, curves=(replace(original.curves[0], context=original.curves[0].context * 2),)
        )
    limits = replace(WireLimits(), **{limit: 1})
    with pytest.raises(WireError):
        dumps(original, limits=limits)
    with pytest.raises(WireError):
        loads(dumps(original), limits=limits)


def test_conflict_and_arithmetic_keep_author_identity_and_context() -> None:
    original = document()
    entry = original.curves[0]
    duplicate = replace(entry.definition, segments=entry.definition.segments * 2)
    with pytest.raises(DocumentConflict) as failure:
        replace(original, curves=(replace(entry, definition=duplicate),)).prepare()
    assert failure.value.curve_id == entry.id
    assert failure.value.context == entry.context
    assert failure.value.conflict.first.source is not None
    domain = original.domains[0]
    tween = Tween(
        domain.at(0), domain.at(1), Scalar(0), Scalar(1), Ease.IN_QUINT, SourceSpan("a.py", 7)
    )
    prepared = replace(
        original, curves=(replace(entry, definition=Curve(domain, Scalar(0), (tween,))),)
    ).prepare()
    with pytest.raises(DocumentArithmeticError) as arithmetic:
        prepared.get(entry.id).at(domain.at(Fraction(1, 10**5000)))
    assert arithmetic.value.curve_id == entry.id
    assert arithmetic.value.context == entry.context
    assert arithmetic.value.arithmetic.segment is tween
    assert arithmetic.value.arithmetic.source == tween.source
