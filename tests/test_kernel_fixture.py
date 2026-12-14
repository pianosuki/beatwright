"""Experimental lowering preserves the reference program without sampling it."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import replace
from fractions import Fraction

import pytest
from pytest import MonkeyPatch

from beatwright.model.affine import Affine, Point, Space, SpaceMap, Vector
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
from beatwright.model.ir.clocks import (
    ClockView,
    LocalBinding,
    PlacedBinding,
    Placement,
    ReverseOp,
    TempoDefinition,
)
from beatwright.model.ir.curves import CurveEntry, SourceFrame
from beatwright.model.ir.kernel_fixture import (
    FixtureError,
    fixture_batch,
    fixture_policy,
    fixture_value,
    lower_fixture,
    reference_fixture,
)
from beatwright.model.ir.program_runtime import ProgramQuery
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
    PreparedProgram,
    QueryDomain,
    Radians,
    Ref,
    ScalarMath,
    Signal,
    SignalValue,
    Spatial,
)
from beatwright.model.temporal import (
    ClipClock,
    ClockDomain,
    Duration,
    Instant,
    LocalInstant,
    MeterEvent,
    Side,
    TempoEvent,
    TempoMap,
    Unit,
    ms,
    pulses,
    quarters,
)


def step_program() -> PreparedProgram:
    source, local = (
        ClockDomain("source", Unit.MILLISECONDS),
        ClockDomain("local", Unit.MILLISECONDS),
    )
    shape, canvas = Space("shape"), Space("canvas")
    context = (SourceFrame("日本語", SourceSpan("scenes/海.py", 7, 2)),)
    return EvaluationProgram(
        "exact",
        domains=(source, local),
        curves=(
            CurveEntry(
                "value",
                Curve(
                    source,
                    Scalar(-0.0),
                    (
                        Step(source.at(Fraction(8, 3)), Scalar(30)),
                        Step(source.at(0), Scalar(10)),
                        Step(source.at(Fraction(4, 3)), Scalar(20)),
                    ),
                ),
                context,
            ),
        ),
        views=(
            ClockView(
                "reverse",
                "source",
                "local",
                ClipClock(Duration(Fraction(8, 3), Unit.MILLISECONDS)),
                (ReverseOp(),),
                context,
            ),
        ),
        placements=(
            Placement("placement", "reverse", Instant(Fraction(2**80, 3)), context=context),
        ),
        bindings=(PlacedBinding("read-value", "value", "placement", context),),
        spaces=(shape, canvas),
        signals=(
            Signal("read", BindingRead("read-value"), context),
            Signal("zero", Constant(Scalar(0))),
            Signal("pair", PackVec2(Ref("read"), Ref("zero"))),
            Signal("point", Spatial(Ref("pair"), "shape", Kind.POINT)),
            Signal("map", Constant(SpaceMap(Affine.scale(2, 1), shape, canvas))),
            Signal("out", Apply(Ref("map"), Ref("point")), context),
        ),
        outputs=(Ref("out"),),
    ).prepare()


def test_lowering_resolves_clock_and_keeps_identity_without_sampling(
    monkeypatch: MonkeyPatch,
) -> None:
    program = step_program()

    def no_evaluation(*args: object, **kwargs: object) -> None:
        raise AssertionError("Lowering sampled a program")

    monkeypatch.setattr(PreparedProgram, "at", no_evaluation)
    payload = lower_fixture(program)
    data = json.loads(payload)
    assert data["author_sha256"] == hashlib.sha256(data["author_payload"].encode()).hexdigest()
    assert "numerical_profile" not in data
    clock = data["clocks"][0]
    assert clock["source_rate"] == {"numerator": "-1", "denominator": "1"}
    assert clock["source_start"] == clock["source_extent"] == {"numerator": "8", "denominator": "3"}
    assert clock["start_side"] == clock["end_side"] == "right"
    assert data["curves"][0]["default"]["bits"] == "8000000000000000"
    assert [step["value"]["bits"] for step in data["curves"][0]["steps"]] == [
        fixture_value(Scalar(n))["bits"] for n in (10, 20, 30)
    ]
    assert data["instructions"][0]["context"] == [
        {"label": "日本語", "source": {"path": "scenes/海.py", "line": "7", "column": "2"}}
    ]
    assert (
        json.loads(data["author_payload"])["curves"][0]["segments"][0]["start"]["numerator"] == "8"
    )


def test_lowering_keeps_unused_local_bindings_and_query_declarations() -> None:
    program = step_program().author
    data = json.loads(
        lower_fixture(
            replace(
                program, bindings=(*program.bindings, LocalBinding("unused", "value", "reverse"))
            ).prepare()
        )
    )
    assert data["clock_profile"] == "beatwright.exact_clocks_v1"
    assert data["bindings"][-1] == {
        "id": "unused",
        "curve": "value",
        "kind": "local_v1",
        "view": "reverse",
        "context": [],
    }
    assert data["local_clocks"][0]["id"] == "reverse"
    local = Signal("unused-local", Constant(Scalar(1)), declared_query=QueryDomain("local"))
    data = json.loads(lower_fixture(replace(program, signals=(*program.signals, local)).prepare()))
    assert data["instructions"][-1]["query"] == {"local_domain": "local"}
    assert "local_clocks" not in data


def musical_program(unit: Unit = Unit.QUARTERS) -> PreparedProgram:
    source, local = ClockDomain("source", unit), ClockDomain("local", unit)
    context = (SourceFrame("時計", SourceSpan("scenes/時計.py", 8)),)
    tempo = TempoDefinition(
        "song",
        TempoMap(
            tempos=(TempoEvent(0, 500), TempoEvent(1000, 250)),
            meters=(MeterEvent(0, 4, 4), MeterEvent(1000, 6, 8)),
            extrapolate_before=True,
            extrapolate_after=True,
        ),
        context,
    )
    return EvaluationProgram(
        "musical",
        domains=(source, local),
        curves=(
            CurveEntry(
                "curve",
                Curve(
                    source,
                    Scalar(-1),
                    (
                        Step(source.at(0), Scalar(0)),
                        Step(source.at(1), Scalar(10)),
                        Step(source.at(2), Scalar(20)),
                        Step(source.at(3), Scalar(30)),
                    ),
                ),
                context,
            ),
        ),
        views=(
            ClockView("view", "source", "local", ClipClock(Duration(3, unit)), context=context),
        ),
        tempos=(tempo,),
        placements=(Placement("placed", "view", Instant(0), "song", context),),
        bindings=(
            LocalBinding("local-read", "curve", "view", context),
            PlacedBinding("placed-read", "curve", "placed", context),
        ),
        signals=(
            Signal("local", BindingRead("local-read")),
            Signal("placed", BindingRead("placed-read")),
            Signal("constant", Constant(Scalar(-0.0))),
            Signal("source-only", Constant(Scalar(7)), declared_query=QueryDomain("source")),
        ),
        outputs=(Ref("local"),),
    ).prepare()


@pytest.mark.parametrize("unit", (Unit.MILLISECONDS, Unit.QUARTERS))
def test_local_clock_lowering_and_failure_ownership(unit: Unit, monkeypatch: MonkeyPatch) -> None:
    program = musical_program(unit)
    with monkeypatch.context() as patch:
        patch.setattr(PreparedProgram, "at", lambda *a, **kw: pytest.fail("Lowering sampled"))
        data = json.loads(lower_fixture(program))
    assert data["local_clocks"][0]["unit"] == unit.value
    assert data["tempos"] == json.loads(data["author_payload"])["tempos"]
    clock = data["clocks"][0]
    assert (clock.get("unit"), clock.get("tempo")) == (
        ("quarters", "song") if unit is Unit.QUARTERS else (None, None)
    )
    domain = program.author.domains[1]
    rows = json.loads(
        reference_fixture(
            program,
            (
                ProgramQuery(domain.at(-1)),
                ProgramQuery(domain.at(3)),
                ProgramQuery(domain.at(1), Side.LEFT),
                ProgramQuery(domain.at(1)),
            ),
        )
    )["results"]
    failure = rows[0]["failure"]
    assert [row["category"] for row in failure["cause"]] == [
        "signal_evaluation",
        "binding",
        "view",
        "time_domain",
    ]
    assert failure["cause"][2]["context"][0]["source"]["path"] == "scenes/時計.py"
    assert [row["values"][0]["value"] for row in rows[1:]] == [
        fixture_value(Scalar(value)) for value in (30, 0, 10)
    ]


def test_tempo_mapping_uses_exact_piecewise_distance_and_ordered_offsets() -> None:
    program = musical_program()
    result = json.loads(
        reference_fixture(
            program,
            tuple(ProgramQuery(time) for time in (1250, 500, 1000, 1125, 1250)),
            outputs=(Ref("placed"),),
        )
    )["results"]
    assert [row["values"][0]["value"] for row in result] == [
        fixture_value(Scalar(value)) for value in (30, 10, 20, 20, 30)
    ]
    base = program.author
    first = replace(base.placements[0], at=Instant(750) + ms(250) + pulses(1) + quarters(-1))
    second = replace(base.placements[0], at=Instant(750) + pulses(1) + ms(250) + quarters(-1))
    a = json.loads(lower_fixture(replace(base, placements=(first,)).prepare()))["clocks"][0]
    b = json.loads(lower_fixture(replace(base, placements=(second,)).prepare()))["clocks"][0]
    # A backwards quarter crosses the tempo knot in the first ordering.
    assert a["start_ms"] == {"numerator": "750", "denominator": "1"}
    assert b["start_ms"] == {"numerator": "2125", "denominator": "2"}


def test_query_projection_checks_first_mismatch_in_both_directions() -> None:
    program = musical_program()
    local = program.author.domains[1]
    for outputs, query, detail in (
        (
            ("local", "placed"),
            ProgramQuery(local.at(1)),
            "Selected output requires global milliseconds",
        ),
        (("placed", "local"), ProgramQuery(500), "Selected output requires local domain: local"),
        (
            ("constant", "source-only"),
            ProgramQuery(local.at(1)),
            "Selected output requires local domain: source",
        ),
    ):
        row = json.loads(reference_fixture(program, (query,), outputs=tuple(map(Ref, outputs))))[
            "results"
        ][0]
        assert row["failure"]["cause"][0]["detail"] == detail
        assert row["failure"]["output"] is None
    source = program.author.domains[0]
    assert (
        json.loads(
            reference_fixture(program, (ProgramQuery(source.at(0)),), outputs=(Ref("source-only"),))
        )["results"][0]["status"]
        == "success"
    )
    contradictory = ClockDomain(local.id, Unit.MILLISECONDS)
    assert (
        json.loads(reference_fixture(program, (ProgramQuery(contradictory.at(0)),), outputs=()))[
            "results"
        ][0]["failure"]["category"]
        == "query_domain"
    )


def test_local_tween_failure_preserves_view_and_authored_segment() -> None:
    base = musical_program().author
    domain = base.domains[0]
    curve = replace(
        base.curves[0],
        definition=Curve(
            domain,
            Scalar(0),
            (
                Tween(
                    domain.at(0),
                    domain.at(1),
                    Scalar(0),
                    Scalar(1),
                    Ease.LINEAR,
                    SourceSpan("scenes/言葉.py", 42),
                ),
            ),
        ),
    )
    program = replace(base, curves=(curve,)).prepare()
    local = base.domains[1]
    rows = json.loads(
        reference_fixture(
            program,
            (
                ProgramQuery(local.at(Fraction(1, 2**1200))),
                ProgramQuery(local.at(1)),
            ),
        )
    )["results"]
    assert [row["category"] for row in rows[0]["failure"]["cause"]] == [
        "signal_evaluation",
        "binding",
        "view",
        "curve",
        "segment",
        "curve_arithmetic",
    ]
    assert rows[0]["failure"]["cause"][-2]["source"]["line"] == "42"
    assert rows[1]["status"] == "success"


def test_batch_preserves_exact_side_and_semantic_domain_failures() -> None:
    program = step_program()
    unknown = ClockDomain("unknown", Unit.MILLISECONDS)
    encoded = json.loads(
        fixture_batch(
            program,
            (
                ProgramQuery(Fraction(2**80, 3), Side.LEFT),
                ProgramQuery(unknown.at(0)),
                ProgramQuery(program.author.domains[0].at(1)),
            ),
            outputs=(Ref("zero"),),
        )
    )
    assert encoded["queries"][0] == {
        "kind": "global",
        "time": {"numerator": str(2**80), "denominator": "3"},
        "side": "left",
    }
    assert encoded["queries"][1]["domain"] == "unknown"
    assert encoded["outputs"] == ["zero"]
    assert json.loads(fixture_batch(program, (ProgramQuery(0),), outputs=()))["outputs"] == []
    encoded = json.loads(
        fixture_batch(program, (ProgramQuery(ClockDomain("quarters", Unit.QUARTERS).at(0)),))
    )
    assert encoded["queries"][0]["unit"] == "quarters"
    with pytest.raises(FixtureError, match="max_queries"):
        fixture_batch(program, (ProgramQuery(0),) * 4097)


def test_query_transport_refuses_subclasses_with_unrepresentable_identity() -> None:
    class DerivedDomain(ClockDomain):
        pass

    class DerivedInstant(LocalInstant):
        pass

    program = step_program()
    domain = program.author.domains[0]
    queries = (
        ProgramQuery(DerivedDomain(domain.id, domain.unit).at(0)),
        ProgramQuery(DerivedInstant(domain, Fraction(0))),
    )
    for query in queries:
        with pytest.raises(FixtureError, match="exact LocalInstant and ClockDomain"):
            fixture_batch(program, (query,), outputs=(Ref("zero"),))


def test_query_domain_text_admission_counts_utf8_bytes() -> None:
    program = step_program()
    for name in ("x" * 4097, "海" * 1366):
        with pytest.raises(FixtureError, match="max_text_bytes"):
            fixture_batch(program, (ProgramQuery(ClockDomain(name, Unit.MILLISECONDS).at(0)),))
    with pytest.raises(FixtureError, match="valid UTF-8"):
        fixture_batch(program, (ProgramQuery(ClockDomain("x\ud800y", Unit.MILLISECONDS).at(0)),))
    assert "海" * 1365 in fixture_batch(
        program, (ProgramQuery(ClockDomain("海" * 1365, Unit.MILLISECONDS).at(0)),)
    )


def test_query_controls_refuse_whole_request_before_evaluation(monkeypatch: MonkeyPatch) -> None:
    program = step_program()

    def no_evaluation(*args: object, **kwargs: object) -> None:
        raise AssertionError("Malformed request evaluated its first query")

    monkeypatch.setattr(PreparedProgram, "at", no_evaluation)
    for codepoint in (*range(32), *range(127, 160)):
        # Internal controls belong to ClockDomain alone. QueryDomain rejects them.
        domain = ClockDomain(f"x{chr(codepoint)}y", Unit.MILLISECONDS)
        with pytest.raises(FixtureError, match="without controls"):
            reference_fixture(program, (ProgramQuery(0), ProgramQuery(domain.at(0))))


def test_unknown_query_domains_keep_internal_noncontrol_characters() -> None:
    program = step_program()
    for character in (" ", "\u00a0", "\u2000", "\u2028", "\u202f", "\u200b", "\ufeff"):
        domain = ClockDomain(f"x{character}y", Unit.MILLISECONDS)
        queries = (ProgramQuery(domain.at(0)),)
        assert json.loads(fixture_batch(program, queries))["queries"][0]["domain"] == domain.id
        outcome = json.loads(reference_fixture(program, queries, outputs=()))["results"][0]
        assert outcome["failure"]["category"] == "query_domain"


def test_value_tags_and_policy_are_independent() -> None:
    first = fixture_policy()
    first["max_queries"] = 1
    assert fixture_policy()["max_queries"] == 4096
    assert fixture_value(Point(-0.0, 1, Space("shape")))["x"] == "8000000000000000"
    assert fixture_value(Vec2(1, -0.0))["y"] == "8000000000000000"
    with pytest.raises(FixtureError, match="tag"):
        fixture_value(True)


def test_reference_projection_keeps_source_chain_and_later_success() -> None:
    program = step_program()
    anchor = Fraction(2**80, 3)
    result = json.loads(
        reference_fixture(program, (ProgramQuery(anchor - 1), ProgramQuery(anchor)))
    )
    failure, success = result["results"]
    assert failure["failure"]["category"] == "time_domain"
    assert failure["failure"]["signal_id"] == "read"
    assert [item["category"] for item in failure["failure"]["cause"]] == [
        "signal_evaluation",
        "binding",
        "placement",
        "time_domain",
    ]
    assert failure["failure"]["context"][0]["source"]["path"] == "scenes/海.py"
    assert "values" not in failure
    assert success["status"] == "success"
    assert result["plan_sha256"] == hashlib.sha256(lower_fixture(program).encode()).hexdigest()


def test_reference_projection_does_not_hide_unexpected_local_failures(
    monkeypatch: MonkeyPatch,
) -> None:
    program = step_program()

    def unexpected(*args: object, **kwargs: object) -> None:
        raise TypeError("unexpected reference bug")

    monkeypatch.setattr(PreparedProgram, "at", unexpected)
    with pytest.raises(TypeError, match="unexpected reference bug"):
        reference_fixture(
            program, (ProgramQuery(program.author.domains[0].at(0)),), outputs=(Ref("zero"),)
        )


def test_result_budget_stops_before_evaluating_remaining_queries(monkeypatch: MonkeyPatch) -> None:
    from beatwright.model.ir import kernel_fixture

    program = step_program()
    query = ProgramQuery(Fraction(2**80, 3) - 1)
    one_size = len(reference_fixture(program, (query,)).encode("utf-8"))
    policy = fixture_policy()
    policy["max_result_bytes"] = one_size + 1
    monkeypatch.setattr(kernel_fixture, "fixture_policy", lambda: policy.copy())
    original = PreparedProgram.at
    calls = []

    def counted(
        self: PreparedProgram, *args: object, **kwargs: object
    ) -> Mapping[str, SignalValue]:
        calls.append(1)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(PreparedProgram, "at", counted)
    with pytest.raises(FixtureError, match="max_result_bytes"):
        reference_fixture(program, (query,) * 100)
    assert len(calls) == 2


def test_batch_admission_limits_combined_work_and_results() -> None:
    signals = tuple(Signal(f"s{i}", Constant(Scalar(i))) for i in range(25))
    program = EvaluationProgram(
        "wide", signals=signals, outputs=tuple(Ref(row.id) for row in signals)
    ).prepare()
    with pytest.raises(FixtureError, match="max_result_values"):
        fixture_batch(program, (ProgramQuery(0),) * 4001)
    source = step_program().author
    # A deep chain exceeds work admission with a single selected root.
    chain = [Signal("m0", Constant(SpaceMap(Affine.identity(), Space("shape"), Space("shape"))))]
    chain.append(Signal("p0", Constant(Point(1, 2, Space("shape")))))
    for i in range(1, 250):
        chain.append(Signal(f"p{i}", Apply(Ref("m0"), Ref(f"p{i - 1}"))))
    deep = replace(source, signals=tuple(chain), outputs=(Ref("p249"),)).prepare()
    with pytest.raises(FixtureError, match="max_instruction_evaluations"):
        fixture_batch(deep, (ProgramQuery(0),) * 4096)


def tween_program(ease: Ease = Ease.LINEAR, *, tiny: bool = False) -> PreparedProgram:
    base = step_program().author
    source = base.domains[0]
    segments = (
        Step(source.at(3), Scalar(90)),
        Tween(
            source.at(1),
            source.at(2),
            Scalar(-2),
            Scalar(8),
            ease,
            SourceSpan("scenes/波.py", 11, 4),
        ),
        Tween(source.at(2), source.at(3), Scalar(50), Scalar(60), ease),
    )
    if tiny:
        segments = (
            Tween(
                source.at(0),
                source.at(1),
                Scalar(0),
                Scalar(1),
                ease,
                SourceSpan("scenes/波.py", 11),
            ),
        )
    curve = replace(base.curves[0], definition=Curve(source, Scalar(-0.0), segments))
    return replace(base, curves=(curve,)).prepare()


def test_tween_lowering_keeps_authored_ordinals_and_does_not_sample(
    monkeypatch: MonkeyPatch,
) -> None:
    from beatwright.model.curves import PreparedCurve

    def no_sample(*args: object, **kwargs: object) -> None:
        raise AssertionError("lowering sampled curve")

    program = tween_program()
    monkeypatch.setattr(PreparedCurve, "at", no_sample)
    curve = json.loads(lower_fixture(program))["curves"][0]
    assert [row["ordinal"] for row in curve["tweens"]] == [1, 2]
    assert curve["tweens"][0]["source"]["path"] == "scenes/波.py"
    assert curve["tweens"][0]["ease"] == "linear_v1"
    assert len(curve["steps"]) == 1


@pytest.mark.parametrize("ease", tuple(Ease))
def test_tween_arithmetic_failure_keeps_segment_source_and_later_success(ease: Ease) -> None:
    # Reversed placement maps this query to an exact interior below f64 range.
    program = tween_program(ease, tiny=True)
    anchor = Fraction(2**80, 3)
    tiny = Fraction(1, 2**1200)
    result = json.loads(
        reference_fixture(
            program,
            (ProgramQuery(anchor + Fraction(8, 3) - tiny), ProgramQuery(anchor + Fraction(8, 3))),
            outputs=(Ref("read"),),
        )
    )["results"]
    failure = result[0]["failure"]
    assert failure["category"] == "curve_arithmetic"
    assert [row["category"] for row in failure["cause"]] == [
        "signal_evaluation",
        "binding",
        "placement",
        "curve",
        "segment",
        "curve_arithmetic",
    ]
    segment = failure["cause"][-2]
    assert segment["ordinal"] == 0
    assert segment["source"]["path"] == "scenes/波.py"
    assert result[1]["status"] == "success"


@pytest.mark.parametrize(
    "value",
    (
        Vec2(-0.0, 7),
        Angle(-0.0),
        Color(-0.0, 0.25, 0.5, 1, ColorSpace.LINEAR_SRGB),
        Color(1, 0.5, 0.25, -0.0, ColorSpace.ENCODED_SRGB),
    ),
)
def test_typed_values_lower_unused_curves_and_constants_without_sampling(
    value: Angle | Color | Vec2, monkeypatch: MonkeyPatch
) -> None:
    from beatwright.model.curves import PreparedCurve

    base = step_program().author
    domain = base.domains[0]
    entry = CurveEntry("unused-typed", Curve(domain, value, (Step(domain.at(0), value),)))
    program = replace(
        base,
        curves=(*base.curves, entry),
        signals=(*base.signals, Signal("typed-constant", Constant(value))),
    ).prepare()

    def no_sample(*args: object, **kwargs: object) -> None:
        raise AssertionError("lowering sampled curve")

    monkeypatch.setattr(PreparedCurve, "at", no_sample)
    data = json.loads(lower_fixture(program))
    assert data["curves"][-1]["default"] == fixture_value(value)
    assert data["curves"][-1]["steps"][0]["value"] == fixture_value(value)
    assert data["instructions"][-1]["constant"] == fixture_value(value)
    result = json.loads(
        reference_fixture(
            program,
            (ProgramQuery(0),),
            outputs=(Ref("typed-constant"),),
        )
    )
    assert result["results"][0]["values"][0]["value"] == fixture_value(value)


def test_angle_is_unwrapped_and_color_encoding_is_preserved() -> None:
    from beatwright.model.ir.clocks import ClockView

    domain = ClockDomain("time", Unit.MILLISECONDS)
    local = ClockDomain("local", Unit.MILLISECONDS)
    for first, last, expected in (
        (Angle(0), Angle(8), Angle(4)),
        (
            Color(0, 0, 0, 1, ColorSpace.ENCODED_SRGB),
            Color(1, 1, 1, 1, ColorSpace.ENCODED_SRGB),
            Color(0.5, 0.5, 0.5, 1, ColorSpace.ENCODED_SRGB),
        ),
    ):
        author = EvaluationProgram(
            "typed",
            domains=(domain, local),
            curves=(
                CurveEntry(
                    "curve",
                    Curve(
                        domain,
                        first,
                        (Tween(domain.at(0), domain.at(2), first, last, Ease.LINEAR),),
                    ),
                ),
            ),
            views=(ClockView("view", "time", "local", ClipClock(Duration(2, Unit.MILLISECONDS))),),
            placements=(Placement("placed", "view", Instant(0)),),
            bindings=(PlacedBinding("bound", "curve", "placed"),),
            signals=(Signal("read", BindingRead("bound")),),
            outputs=(Ref("read"),),
        )
        result = json.loads(reference_fixture(author.prepare(), (ProgramQuery(1),)))
        assert result["results"][0]["values"][0]["value"] == fixture_value(expected)


def signal_family_program() -> PreparedProgram:
    base = step_program().author
    shape = base.spaces[0]
    nodes = [
        Signal("constant-" + name, Constant(Scalar(value)))
        for name, value in (
            ("zero", -0.0),
            ("one", 1),
            ("two", 2),
            ("ten", 10),
            ("twenty", 20),
        )
    ]

    def ref(name: str) -> Ref:
        return Ref("constant-" + name)

    nodes.extend(
        (
            Signal("sum", ScalarMath(Arithmetic.ADD, ref("one"), ref("two"))),
            Signal("angle", Radians(ref("zero"))),
            Signal("xy", Constant(Vec2(1, 2))),
            Signal("position", Constant(Vec2(3, 4))),
            Signal("pivot", Constant(Vec2(1, 2))),
            Signal("shear", Constant(Vec2(0, 0))),
            Signal("scale", Constant(Vec2(2, 3))),
            Signal("point", Spatial(Ref("xy"), "shape", Kind.POINT)),
            Signal("vector", Spatial(Ref("xy"), "shape", Kind.VECTOR)),
            Signal("vector-constant", Constant(Vector(-0.0, 2, shape))),
            Signal(
                "components",
                Components(
                    "shape",
                    "shape",
                    Ref("position"),
                    Ref("pivot"),
                    Ref("angle"),
                    Ref("shear"),
                    Ref("scale"),
                ),
            ),
            Signal(
                "coefficients",
                Coefficients(
                    "shape",
                    "canvas",
                    ref("one"),
                    ref("zero"),
                    ref("zero"),
                    ref("one"),
                    ref("ten"),
                    ref("twenty"),
                ),
            ),
            Signal("composed", Compose(Ref("coefficients"), Ref("components"))),
            Signal("mixed", MatrixMix(Ref("coefficients"), Ref("composed"), ref("zero"))),
            Signal("inverse", Inverse(Ref("composed"), minimum_rcond=0)),
            Signal("point-out", Apply(Ref("composed"), Ref("point"))),
            Signal("vector-out", Apply(Ref("composed"), Ref("vector"))),
            Signal("roundtrip", Apply(Ref("inverse"), Ref("point-out"))),
        )
    )
    return replace(
        base, signals=tuple(nodes), outputs=tuple(Ref(row.id) for row in nodes)
    ).prepare()


def test_signal_family_lowering_keeps_explicit_fields_without_evaluation(
    monkeypatch: MonkeyPatch,
) -> None:
    program = signal_family_program()

    def no_evaluate(*args: object, **kwargs: object) -> None:
        raise AssertionError("Lowering evaluated a signal")

    monkeypatch.setattr(PreparedProgram, "at", no_evaluate)
    data = json.loads(lower_fixture(program))
    assert data["numerical_profile"] == "beatwright.libm_0_2_16_v1"
    rows = {row["id"]: row for row in data["instructions"]}
    assert rows["sum"]["operator"] == "add"
    assert rows["vector"]["kind"] == "vector"
    assert rows["vector-constant"]["constant"] == fixture_value(Vector(-0.0, 2, Space("shape")))
    assert rows["components"]["source"] == "shape"
    assert rows["coefficients"]["destination"] == "canvas"
    assert rows["inverse"]["minimum_rcond"] == "0000000000000000"
    assert [operand["address"] for operand in rows["components"]["operands"]] == [
        "position",
        "pivot",
        "angle",
        "shear",
        "scale",
    ]


def test_point_and_vector_keep_distinct_translation_and_inverse_spaces() -> None:
    result = json.loads(reference_fixture(signal_family_program(), (ProgramQuery(0),)))
    values = {row["output"]: row["value"] for row in result["results"][0]["values"]}
    assert values["point-out"] == fixture_value(Point(14, 26, Space("canvas")))
    assert values["vector-out"] == fixture_value(Vector(2, 6, Space("canvas")))
    assert values["roundtrip"] == fixture_value(Point(1, 2, Space("shape")))


@pytest.mark.parametrize(
    "mode, category, detail",
    (
        ("divide", "division_by_zero", "float division by zero"),
        ("overflow", "nonfinite_result", "Scalar operation produced a nonfinite f64"),
        ("mix", "value_domain", "mix progress must be in [0,1]"),
    ),
)
def test_signal_domain_errors_are_atomic_and_recognized(
    mode: str, category: str, detail: str
) -> None:
    base = step_program().author
    nodes = [
        Signal("left", Constant(Scalar(1e308))),
        Signal("right", Constant(Scalar(0))),
        Signal("safe", Constant(Scalar(7))),
    ]
    if mode == "mix":
        nodes.extend(
            (
                Signal("map", Constant(SpaceMap(Affine.identity(), *base.spaces))),
                Signal("bad", MatrixMix(Ref("map"), Ref("map"), Ref("left"))),
            )
        )
    else:
        operator = Arithmetic.DIVIDE if mode == "divide" else Arithmetic.MULTIPLY
        right = "right" if mode == "divide" else "left"
        nodes.append(Signal("bad", ScalarMath(operator, Ref("left"), Ref(right))))
    program = replace(base, signals=tuple(nodes), outputs=(Ref("safe"), Ref("bad"))).prepare()
    rows = json.loads(reference_fixture(program, (ProgramQuery(0), ProgramQuery(1))))["results"]
    for row in rows:
        assert row["status"] == "failure" and "values" not in row
        assert row["failure"]["category"] == category
        assert row["failure"]["signal_id"] == "bad"
        assert row["failure"]["output_index"] == 1
        assert row["failure"]["cause"][-1]["detail"] == detail
    safe = json.loads(reference_fixture(program, (ProgramQuery(0),), outputs=(Ref("safe"),)))
    assert safe["results"][0]["status"] == "success"


@pytest.mark.parametrize(
    "cause",
    (ArithmeticError("unexpected scalar failure"), ValueError("mix progress must be in [0,1]")),
)
def test_scalar_reference_does_not_relabel_unexpected_errors(
    monkeypatch: MonkeyPatch, cause: ArithmeticError | ValueError
) -> None:
    from beatwright.model.ir.signals import SignalEvaluationError

    program = signal_family_program()
    signal = next(node for node in program.order if node.id == "sum")

    def unexpected(*args: object, **kwargs: object) -> None:
        raise SignalEvaluationError(signal, cause)

    monkeypatch.setattr(PreparedProgram, "at", unexpected)
    with pytest.raises(SignalEvaluationError):
        reference_fixture(program, (ProgramQuery(0),))
