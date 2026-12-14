"""Flat program transport retains author data and enforces strict admission."""

from __future__ import annotations

import hashlib
import json
import math
from fractions import Fraction

import pytest

from beatwright.model.affine import Affine, Point, Space, SpaceMap, Vector
from beatwright.model.curves import Angle, Color, ColorSpace, Curve, Scalar, SourceSpan, Step, Vec2
from beatwright.model.ir.clock_codec import clock_dumps, clock_loads
from beatwright.model.ir.clocks import (
    ClockDocument,
    ClockView,
    LocalBinding,
    PlacedBinding,
    Placement,
    ReverseOp,
    TempoDefinition,
)
from beatwright.model.ir.codec import WireError, dumps, loads
from beatwright.model.ir.curves import CurveDocument, CurveEntry, SourceFrame
from beatwright.model.ir.program_codec import (
    ProgramWireLimits,
    program_dumps,
    program_fingerprint,
    program_import_clocks,
    program_loads,
)
from beatwright.model.ir.signals import (
    Apply,
    Arithmetic,
    BindingRead,
    Coefficients,
    Components,
    Compose,
    Constant,
    EvaluationProgram,
    Inverse,
    Kind,
    MatrixMix,
    PackVec2,
    QueryDomain,
    Radians,
    Ref,
    ScalarMath,
    Signal,
    SignalType,
    Spatial,
)
from beatwright.model.temporal import (
    ClipClock,
    ClockDomain,
    Instant,
    MeterEvent,
    Side,
    TempoEvent,
    TempoMap,
    Unit,
    quarters,
)


def _program() -> EvaluationProgram:
    source, dest = (ClockDomain(x, Unit.QUARTERS) for x in ("source", "destination"))
    huge = 2**300 + 1
    frame = SourceFrame("authored", SourceSpan("song.py", huge))
    curve = CurveEntry(
        "curve",
        Curve(
            source,
            Scalar(0),
            (
                Step(source.at(Fraction(huge, 3)), Scalar(1), SourceSpan("song.py", 7)),
                Step(source.at(Fraction(huge, 3) + 1), Scalar(2)),
            ),
        ),
        (frame,),
    )
    view = ClockView(
        "view",
        "source",
        "destination",
        ClipClock(quarters(Fraction(huge, 3) + 1)),
        (ReverseOp(),),
        (frame,),
    )
    local, world = Space("local"), Space("world")
    r = Ref
    signals = (
        Signal("scalar", Constant(Scalar(-0.0)), (frame,), SignalType(Kind.SCALAR), QueryDomain()),
        Signal("vec", Constant(Vec2(2, 3))),
        Signal("angle", Constant(Angle(0.25))),
        Signal("color", Constant(Color(0.1, 0.2, 0.3, 1, ColorSpace.LINEAR_SRGB))),
        Signal("point", Constant(Point(1, 2, local))),
        Signal("vector", Constant(Vector(3, 4, local))),
        Signal("map", Constant(SpaceMap(Affine.identity(), local, world))),
        Signal("read", BindingRead("binding"), declared_query=QueryDomain("destination")),
        Signal("math", ScalarMath(Arithmetic.ADD, r("scalar"), r("scalar"))),
        Signal("pack", PackVec2(r("scalar"), r("scalar"))),
        Signal("radians", Radians(r("scalar"))),
        Signal("spatial", Spatial(r("vec"), "local", Kind.POINT)),
        Signal(
            "components",
            Components("local", "world", r("vec"), r("vec"), r("angle"), r("vec"), r("vec")),
        ),
        Signal("coefficients", Coefficients("local", "world", *(r("scalar"),) * 6)),
        Signal("compose", Compose(r("inverse"), r("map"))),
        Signal("mix", MatrixMix(r("map"), r("components"), r("scalar"))),
        Signal("apply", Apply(r("map"), r("point"))),
        Signal("inverse", Inverse(r("map"), 0.125)),
    )
    return EvaluationProgram(
        "program",
        (source, dest),
        (curve,),
        (view,),
        tempos=(
            TempoDefinition(
                "tempo",
                TempoMap(
                    tempos=(TempoEvent(0, 500), TempoEvent(1000, 250)),
                    meters=(MeterEvent(0, 7, 8),),
                    extrapolate_before=True,
                    extrapolate_after=True,
                ),
            ),
        ),
        placements=(Placement("place", "view", Instant(Fraction(huge, 7)), "tempo", (frame,)),),
        bindings=(
            LocalBinding("binding", "curve", "view", (frame,)),
            PlacedBinding("placed", "curve", "place", (frame,)),
        ),
        spaces=(local, world),
        signals=signals,
        outputs=(r("read"), r("apply")),
    )


def test_roundtrip_all_operations_values_and_exact_clock() -> None:
    program = _program()
    payload = program_dumps(program)
    restored = program_loads(payload)
    assert restored == program
    assert program_dumps(restored) == payload
    assert program_fingerprint(restored) == program_fingerprint(program)
    assert math.copysign(1, restored.signals[0].operation.value.value) == -1
    original, loaded = program.prepare(), restored.prepare()
    domain = program.domains[1]
    for position in (Fraction(0), Fraction(1), Fraction(2**300 + 1, 3)):
        for side in (None, Side.LEFT, Side.RIGHT):
            assert loaded.at(domain.at(position), outputs=(Ref("read"),), side=side) == original.at(
                domain.at(position), outputs=(Ref("read"),), side=side
            )


def test_strict_root_duplicate_keys_and_unknown_operation() -> None:
    payload = program_dumps(_program())
    root = json.loads(payload)
    root["unexpected"] = 1
    with pytest.raises(WireError):
        program_loads(json.dumps(root))
    with pytest.raises(WireError):
        program_loads(payload.replace("{", '{"schema":"duplicate",', 1))
    with pytest.raises(WireError):
        program_loads(b"\xff")
    root = json.loads(payload)
    root["signals"][0]["op"] = "future_v999"
    with pytest.raises(WireError):
        program_loads(json.dumps(root))
    root = json.loads(payload)
    root["signals"][0]["extra"] = 1
    with pytest.raises(WireError):
        program_loads(json.dumps(root))


def test_wire_limits_validate_positive_integers() -> None:
    for value in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            ProgramWireLimits(max_signals=value)


def test_legacy_codec_bytes_remain_stable() -> None:
    program = _program()
    curves = CurveDocument("curves", program.domains, program.curves)
    clocks = ClockDocument(
        "clocks", curves, program.views, program.tempos, program.placements, program.bindings
    )
    curve_bytes, clock_bytes = dumps(curves), clock_dumps(clocks)
    assert (
        hashlib.sha256(curve_bytes.encode()).hexdigest()
        == "af5a8a354930e8358f8f0971f2dd28d0ae6704e2d9ea4520cb42a0e93a71c1e9"
    )
    assert (
        hashlib.sha256(clock_bytes.encode()).hexdigest()
        == "4852a058534e85cb77bbd2398ab9f444e404850ccd00d6fcec6688f640573030"
    )
    program_loads(program_dumps(program))
    assert dumps(loads(curve_bytes)) == curve_bytes
    assert clock_dumps(clock_loads(clock_bytes)) == clock_bytes
    imported = program_import_clocks(clock_bytes)
    assert imported.program == EvaluationProgram.from_clocks(clocks)
    assert imported.manifest.curve_document_id == "curves"
    assert imported.manifest.clock_document_id == "clocks"


def test_aggregate_signal_reference_and_context_budgets() -> None:
    frame = SourceFrame("source", SourceSpan("song.py", 1))
    nodes = (
        Signal("one", Constant(Scalar(1)), (frame,)),
        Signal("two", Constant(Scalar(2)), (frame,)),
        Signal("a", ScalarMath(Arithmetic.ADD, Ref("one"), Ref("two"))),
        Signal("b", ScalarMath(Arithmetic.ADD, Ref("one"), Ref("two"))),
    )
    program = EvaluationProgram("p", signals=nodes, outputs=(Ref("a"),))
    payload = program_dumps(program)
    for limits in (ProgramWireLimits(max_operand_refs=3), ProgramWireLimits(max_source_frames=1)):
        with pytest.raises(WireError):
            program_loads(payload, limits=limits)
        with pytest.raises(WireError):
            program_dumps(program, limits=limits)
    assert (
        program_loads(payload, limits=ProgramWireLimits(max_operand_refs=4, max_source_frames=2))
        == program
    )


def test_numeric_token_kinds_are_not_interchangeable() -> None:
    root = json.loads(program_dumps(_program()))
    # Encode exact positions as strings and f64 values as JSON numbers.
    root["signals"][0]["value"]["value"] = "0"
    with pytest.raises(WireError):
        program_loads(json.dumps(root))
    root = json.loads(program_dumps(_program()))
    root["signals"][0]["value"]["value"] = True
    with pytest.raises(WireError):
        program_loads(json.dumps(root))
    root = json.loads(program_dumps(_program()))
    root["curves"][0]["context"][0]["source"]["line"] = 1
    with pytest.raises(WireError):
        program_loads(json.dumps(root))


def test_writer_checks_constant_spaces_and_roundtrips_declared_spaces() -> None:
    local, world = Space("local"), Space("world")
    values = (
        Point(1, 2, local),
        Vector(3, 4, local),
        SpaceMap(Affine.identity(), local, world),
    )
    for index, value in enumerate(values):
        signal = Signal(f"constant-{index}", Constant(value))
        missing = EvaluationProgram("p", signals=(signal,))
        with pytest.raises(WireError, match=signal.id):
            program_dumps(missing)
        declared = EvaluationProgram("p", spaces=(local, world), signals=(signal,))
        assert program_loads(program_dumps(declared)) == declared


def test_dangling_ordinary_signal_ref_remains_inspectable() -> None:
    program = EvaluationProgram(
        "p", signals=(Signal("sum", ScalarMath(Arithmetic.ADD, Ref("missing"), Ref("missing"))),)
    )
    restored = program_loads(program_dumps(program))
    assert restored == program
    with pytest.raises(ValueError, match="Unknown dependency"):
        restored.prepare()
