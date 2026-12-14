"""Signal graph preparation and stateless evaluation contracts."""

from __future__ import annotations

import math
from random import Random

import pytest

from beatwright.model.affine import Affine, Point, Space, SpaceMap, Vector
from beatwright.model.curves import Curve, Scalar, SourceSpan, Step, Vec2
from beatwright.model.ir.clocks import (
    ClockDocument,
    ClockView,
    LocalBinding,
    PlacedBinding,
    Placement,
    ReverseOp,
    TempoDefinition,
)
from beatwright.model.ir.curves import CurveDocument, CurveEntry, SourceFrame
from beatwright.model.ir.signals import (
    ANGLE,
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
    Operation,
    PackVec2,
    PreparedProgram,
    QueryDomain,
    Radians,
    Ref,
    ScalarMath,
    Signal,
    SignalError,
    SignalEvaluationError,
    Spatial,
)
from beatwright.model.temporal import (
    ClipClock,
    ClockDomain,
    Instant,
    Side,
    TempoEvent,
    TempoMap,
    Unit,
    quarters,
)


def s(name: str, op: Operation, **kwargs: object) -> Signal:
    return Signal(name, op, **kwargs)


def r(name: str) -> Ref:
    return Ref(name)


def test_operations_and_spatial_results() -> None:
    local, parent, world = (Space(x) for x in ("local", "parent", "world"))
    nodes = [s("one", Constant(Scalar(1))), s("two", Constant(Scalar(2)))]
    for op, _expected in (
        (Arithmetic.ADD, 3),
        (Arithmetic.SUBTRACT, -1),
        (Arithmetic.MULTIPLY, 2),
        (Arithmetic.DIVIDE, 0.5),
    ):
        nodes.append(s(op.value, ScalarMath(op, r("one"), r("two"))))
    nodes += [
        s("pair", PackVec2(r("one"), r("two"))),
        s("angle", Radians(r("one"))),
        s("point", Spatial(r("pair"), "local", Kind.POINT)),
        s("vector", Spatial(r("pair"), "local", Kind.VECTOR)),
        s(
            "child",
            Components("local", "parent", r("pair"), r("pair"), r("angle"), r("pair"), r("pair")),
        ),
        s(
            "parent",
            Coefficients(
                "parent", "world", r("two"), r("one"), r("one"), r("two"), r("one"), r("two")
            ),
        ),
        s("worldmap", Compose(r("parent"), r("child"))),
        s("mixed", MatrixMix(r("worldmap"), r("worldmap"), r("divide"))),
        s("inverse", Inverse(r("mixed"))),
        s("p", Apply(r("mixed"), r("point"))),
        s("v", Apply(r("mixed"), r("vector"))),
        s("roundtrip", Apply(r("inverse"), r("p"))),
    ]
    out = tuple(r(n) for n in ("add", "subtract", "multiply", "divide", "p", "v", "roundtrip"))
    result = (
        EvaluationProgram(
            "program", spaces=(local, parent, world), signals=tuple(nodes), outputs=out
        )
        .prepare()
        .at(0)
    )
    assert [result[n].value for n in ("add", "subtract", "multiply", "divide")] == [3, -1, 2, 0.5]
    matrix = Affine(2, 1, 1, 2, 1, 2).compose(
        Affine.components(
            position=(1, 2), pivot=(1, 2), angle_radians=1, shear=(1, 2), scale=(1, 2)
        )
    )
    assert (result["p"].x, result["p"].y) == pytest.approx(matrix.apply_point(1, 2))
    assert (result["v"].x, result["v"].y) == pytest.approx(matrix.apply_vector(1, 2))
    assert result["roundtrip"].space == local
    assert (result["roundtrip"].x, result["roundtrip"].y) == pytest.approx((1, 2))


def test_validation_errors_include_operand_and_cycle_chain() -> None:
    a, b = Space("a"), Space("b")
    cases = [
        ((s("x", Constant(Vec2(1, 2))), s("bad", Radians(r("x")))), "value"),
        (
            (
                s("x", Constant(SpaceMap(Affine.identity(), a, b))),
                s("bad", Compose(r("x"), r("x"))),
            ),
            "child",
        ),
        (
            (
                s("x", Constant(SpaceMap(Affine.identity(), a, b))),
                s("v", Constant(Point(0, 0, b))),
                s("bad", Apply(r("x"), r("v"))),
            ),
            "value",
        ),
        ((s("bad", Radians(r("missing"))),), "value"),
    ]
    for nodes, operand in cases:
        with pytest.raises(SignalError) as error:
            EvaluationProgram("p", spaces=(a, b), signals=nodes).prepare()
        assert error.value.signal_id == "bad"
        assert error.value.operand == operand
    with pytest.raises(SignalError, match="Declared result"):
        EvaluationProgram(
            "p", signals=(s("x", Constant(Scalar(1)), declared_type=ANGLE),)
        ).prepare()
    with pytest.raises(SignalError, match="Undeclared space"):
        EvaluationProgram("p", signals=(s("x", Constant(Vector(0, 0, a))),)).prepare()
    with pytest.raises(SignalError) as error:
        EvaluationProgram(
            "p", signals=(s("a", Radians(r("b"))), s("b", Radians(r("c"))), s("c", Radians(r("a"))))
        ).prepare()
    assert error.value.chain == ("a", "b", "c", "a")
    with pytest.raises(TypeError):
        bool(r("a"))
    with pytest.raises(TypeError):
        bool(s("a", Constant(Scalar(1))))


def test_atomic_failure_and_reachable_outputs() -> None:
    nodes = (
        s("one", Constant(Scalar(1))),
        s("zero", Constant(Scalar(0))),
        s(
            "bad",
            ScalarMath(Arithmetic.DIVIDE, r("one"), r("zero")),
            context=(SourceFrame("file", SourceSpan("scene.py", 2)),),
        ),
    )
    program = EvaluationProgram("p", signals=nodes, outputs=(r("one"), r("bad"))).prepare()
    assert program.at(0, outputs=(r("one"),))["one"] == Scalar(1)
    with pytest.raises(SignalEvaluationError) as error:
        program.at(0)
    assert error.value.signal_id == "bad"
    assert isinstance(error.value.cause, ZeroDivisionError)
    assert error.value.context == nodes[-1].context


def test_deep_dag_and_reordered_stable_ids() -> None:
    nodes = [s("zero", Constant(Scalar(0))), s("one", Constant(Scalar(1)))]
    previous = "zero"
    for i in range(1500):
        name = f"n{i}"
        nodes.append(s(name, ScalarMath(Arithmetic.ADD, r(previous), r("one"))))
        previous = name

    def prepared(items: list[Signal]) -> PreparedProgram:
        return EvaluationProgram("p", signals=tuple(items), outputs=(r(previous),)).prepare()

    first, second = prepared(nodes), prepared(list(reversed(nodes)))
    assert first.at(0) == second.at(0) == {previous: Scalar(1500)}
    assert set(first.types) == set(second.types) == {node.id for node in nodes}


def test_animated_nested_rig_reversal_tempo_and_random_seeks() -> None:
    source = ClockDomain("source", Unit.QUARTERS)
    destination = ClockDomain("destination", Unit.QUARTERS)
    curve = Curve(
        source,
        Scalar(0),
        (Step(source.at(1), Scalar(math.pi / 2)), Step(source.at(4), Scalar(math.pi))),
    )
    view = ClockView("view", source.id, destination.id, ClipClock(quarters(4)), (ReverseOp(),))
    tempo = TempoMap(
        tempos=(TempoEvent(0, 500), TempoEvent(1000, 250)),
        extrapolate_before=True,
        extrapolate_after=True,
    )
    clocks = ClockDocument(
        "clocks",
        CurveDocument("curves", (source, destination), (CurveEntry("angle_curve", curve),)),
        (view,),
        (TempoDefinition("tempo", tempo),),
        (Placement("placed", "view", Instant(0), "tempo"),),
        (
            LocalBinding("local", "angle_curve", "view"),
            PlacedBinding("global", "angle_curve", "placed"),
        ),
    )
    spaces = tuple(Space(x) for x in ("hand", "shoulder", "world"))
    nodes = (
        s("read", BindingRead("global")),
        s("angle", Radians(r("read"))),
        s("zero", Constant(Vec2(0, 0))),
        s("scale", Constant(Vec2(1, 1))),
        s("parent", Constant(SpaceMap(Affine.scale(2, 1), spaces[1], spaces[2]))),
        s(
            "child",
            Components("hand", "shoulder", r("zero"), r("zero"), r("angle"), r("zero"), r("scale")),
        ),
        s("worldmap", Compose(r("parent"), r("child"))),
        s("tip", Constant(Point(1, 0, spaces[0]))),
        s("out", Apply(r("worldmap"), r("tip"))),
    )
    prepared = EvaluationProgram.from_clocks(
        clocks, spaces=spaces, signals=nodes, outputs=(r("out"),)
    ).prepare()
    bound = clocks.prepare().get_placed("global")
    queries = [
        (t, side) for t in (0, 250, 500, 1000, 1250, 1500) for side in (None, Side.LEFT, Side.RIGHT)
    ]
    Random(42).shuffle(queries)
    for t, side in queries * 2:
        angle = bound.at(t, side=side).value
        actual = prepared.at(t, side=side)["out"]
        assert (actual.x, actual.y) == pytest.approx(
            (2 * math.cos(angle), math.sin(angle)), abs=1e-14
        )
    local_nodes = (
        s("localread", BindingRead("local")),
        s("globalread", BindingRead("global")),
        s("bad", ScalarMath(Arithmetic.ADD, r("localread"), r("globalread"))),
    )
    with pytest.raises(SignalError, match="Incompatible query domains"):
        EvaluationProgram.from_clocks(clocks, signals=local_nodes).prepare()
    with pytest.raises(TypeError, match="requires query"):
        prepared.at(destination.at(1))
    with pytest.raises(SignalError, match="Declared query"):
        EvaluationProgram.from_clocks(
            clocks,
            signals=(s("x", BindingRead("global"), declared_query=QueryDomain("destination")),),
        ).prepare()


def test_query_validation_and_immutable_diagnostics() -> None:
    domain = ClockDomain("local", Unit.MILLISECONDS)
    program = EvaluationProgram(
        "p",
        domains=(domain,),
        signals=(s("one", Constant(Scalar(1)), declared_query=QueryDomain("local")),),
        outputs=(r("one"),),
    ).prepare()
    assert program.at(domain.at("1/3"))["one"] == Scalar(1)
    with pytest.raises(TypeError, match="requires query"):
        program.at(0)
    with pytest.raises(ValueError, match="Unknown output"):
        program.at(domain.at(0), outputs=(r("missing"),))
    with pytest.raises(TypeError):
        program.types["one"] = ANGLE
    with pytest.raises(TypeError):
        program.at(domain.at(0))["one"] = Scalar(2)
    with pytest.raises(ValueError, match="Repeated output"):
        program.at(domain.at(0), outputs=(r("one"), r("one")))
    for threshold in (1, True, math.inf, -1):
        with pytest.raises((TypeError, ValueError)):
            Inverse(r("map"), minimum_rcond=threshold)
    failing = EvaluationProgram(
        "p",
        signals=(
            s("zero", Constant(Scalar(0))),
            s("bad", ScalarMath(Arithmetic.DIVIDE, r("zero"), r("zero"))),
        ),
        outputs=(r("bad"),),
    ).prepare()
    with pytest.raises(SignalEvaluationError) as error:
        failing.at(0)
    assert error.value.operands == {"left": r("zero"), "right": r("zero")}
    with pytest.raises(TypeError):
        error.value.operands["left"] = r("bad")


@pytest.mark.parametrize("base", [Point, Vector])
def test_spatial_constant_tags_are_closed(base: type[Point] | type[Vector]) -> None:
    class Derived(base):
        pass

    with pytest.raises(TypeError, match="explicit value tag"):
        Constant(Derived(1, 2, Space("local")))
