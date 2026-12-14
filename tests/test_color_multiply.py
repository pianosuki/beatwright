"""Typed color multiplication across author, wire, and exact fixture layers."""

from __future__ import annotations

import json

import pytest

from beatwright.model.curves import Color, ColorSpace, Scalar
from beatwright.model.ir.codec import WireError
from beatwright.model.ir.kernel_fixture import fixture_value, lower_fixture, reference_fixture
from beatwright.model.ir.program_codec import program_dumps, program_loads
from beatwright.model.ir.program_runtime import ProgramQuery
from beatwright.model.ir.signals import (
    ColorMultiply,
    Constant,
    EvaluationProgram,
    Kind,
    QueryDomain,
    Ref,
    Signal,
    SignalError,
    SignalType,
)
from beatwright.model.temporal import ClockDomain, Unit


def _program(space: ColorSpace = ColorSpace.LINEAR_SRGB) -> EvaluationProgram:
    return EvaluationProgram(
        "colors",
        signals=(
            Signal("left", Constant(Color(-0.0, 0.5, 1.0, 0.25, space))),
            Signal("right", Constant(Color(1.0, 0.25, 0.5, 0.5, space))),
            Signal("product", ColorMultiply(Ref("left"), Ref("right"))),
        ),
        outputs=(Ref("product"),),
    )


@pytest.mark.parametrize("space", tuple(ColorSpace))
def test_color_multiply_reference_codec_and_fixture(space: ColorSpace) -> None:
    author = _program(space)
    payload = program_dumps(author)
    assert '"op":"color_multiply_v1"' in payload
    loaded = program_loads(payload)
    assert program_dumps(loaded) == payload
    prepared = loaded.prepare()
    assert prepared.types["product"] == SignalType(Kind.COLOR, color_space=space)
    value = prepared.at(0)["product"]
    assert value == Color(-0.0, 0.125, 0.5, 0.125, space)
    assert fixture_value(value)["r"] == "8000000000000000"
    plan = json.loads(lower_fixture(prepared))
    node = next(row for row in plan["instructions"] if row["id"] == "product")
    assert node["op"] == "color_multiply_v1"
    assert [row["address"] for row in node["operands"]] == ["left", "right"]
    assert node["type"]["color_space"] == space.value
    result = json.loads(reference_fixture(prepared, (ProgramQuery(0),)))
    assert result["results"][0]["values"][0]["value"] == fixture_value(value)


def test_color_multiply_rejects_wrong_operand_and_space_even_when_unused() -> None:
    for other, operand in (
        (Scalar(1), "right"),
        (Color(1, 1, 1, 1, ColorSpace.ENCODED_SRGB), "right"),
    ):
        author = EvaluationProgram(
            "bad",
            signals=(
                Signal("left", Constant(Color(1, 1, 1, 1, ColorSpace.LINEAR_SRGB))),
                Signal("right", Constant(other)),
                Signal("unused", ColorMultiply(Ref("left"), Ref("right"))),
            ),
        )
        with pytest.raises(SignalError) as error:
            author.prepare()
        assert error.value.signal_id == "unused"
        assert error.value.operand == operand


def test_color_multiply_rejects_invalid_declared_type_and_query_join() -> None:
    author = _program()
    author = EvaluationProgram(
        "bad_type",
        signals=(
            *author.signals[:2],
            Signal("product", author.signals[2].operation, declared_type=SignalType(Kind.SCALAR)),
        ),
    )
    with pytest.raises(SignalError, match="Declared result type"):
        author.prepare()

    local = ClockDomain("local", Unit.MILLISECONDS)
    author = EvaluationProgram(
        "bad_query",
        domains=(local,),
        signals=(
            Signal(
                "left",
                Constant(Color(1, 1, 1, 1, ColorSpace.LINEAR_SRGB)),
                declared_query=QueryDomain("local"),
            ),
            Signal(
                "right",
                Constant(Color(1, 1, 1, 1, ColorSpace.LINEAR_SRGB)),
                declared_query=QueryDomain(),
            ),
            Signal("product", ColorMultiply(Ref("left"), Ref("right"))),
        ),
    )
    with pytest.raises(SignalError, match="Incompatible query domains") as error:
        author.prepare()
    assert error.value.operand == "right"


def test_color_multiply_joins_a_local_query_domain() -> None:
    local = ClockDomain("local", Unit.MILLISECONDS)
    author = EvaluationProgram(
        "local_colors",
        domains=(local,),
        signals=(
            Signal(
                "left",
                Constant(Color(0.5, 0.5, 0.5, 0.5, ColorSpace.LINEAR_SRGB)),
                declared_query=QueryDomain("local"),
            ),
            Signal("right", Constant(Color(0.5, 0.5, 0.5, 0.5, ColorSpace.LINEAR_SRGB))),
            Signal("product", ColorMultiply(Ref("left"), Ref("right"))),
        ),
        outputs=(Ref("product"),),
    )
    prepared = author.prepare()
    assert prepared.queries["product"] == QueryDomain("local")
    assert prepared.at(local.at(0))["product"].r == 0.25
    with pytest.raises(TypeError, match="requires query"):
        prepared.at(0)


def test_color_multiply_wire_requires_exact_fields() -> None:
    data = json.loads(program_dumps(_program()))
    node = data["signals"][2]
    node["operator"] = "multiply"
    with pytest.raises(WireError):
        program_loads(json.dumps(data))
