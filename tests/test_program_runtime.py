"""Batch reference policy without a second signal evaluator."""

from __future__ import annotations

from fractions import Fraction

import pytest

from beatwright.model.curves import Scalar
from beatwright.model.ir.program_runtime import (
    BatchLimits,
    PreparedBatch,
    ProgramQuery,
    QueryFailure,
    QuerySuccess,
)
from beatwright.model.ir.signals import (
    Arithmetic,
    Constant,
    EvaluationProgram,
    PreparedProgram,
    Ref,
    ScalarMath,
    Signal,
)


def failure_program() -> PreparedProgram:
    return EvaluationProgram(
        "batch",
        signals=(
            Signal("one", Constant(Scalar(1))),
            Signal("zero", Constant(Scalar(0))),
            Signal("bad", ScalarMath(Arithmetic.DIVIDE, Ref("one"), Ref("zero"))),
            Signal("a", ScalarMath(Arithmetic.ADD, Ref("bad"), Ref("one"))),
            Signal("b", ScalarMath(Arithmetic.MULTIPLY, Ref("bad"), Ref("one"))),
            Signal("other-failure", ScalarMath(Arithmetic.DIVIDE, Ref("zero"), Ref("zero"))),
        ),
        outputs=(Ref("one"), Ref("a"), Ref("b"), Ref("other-failure")),
    ).prepare()


def test_topological_failure_and_shared_root_attribution() -> None:
    program = failure_program()
    batch = PreparedBatch(program, (Ref("other-failure"), Ref("b"), Ref("a")))
    first, second = batch.evaluate((ProgramQuery("1/3"), ProgramQuery(5)))
    assert isinstance(first, QueryFailure) and isinstance(second, QueryFailure)
    assert first.output_id == second.output_id == "b"
    assert first.output_index == second.output_index == 1
    assert first.error.signal_id == second.error.signal_id == "bad"
    assert isinstance(first.error.cause, ZeroDivisionError)
    assert (first.index, second.index) == (0, 1)
    # Pick the first affected root in request order, skipping any earlier unrelated roots.
    failure = PreparedBatch(program, (Ref("a"), Ref("b"))).evaluate((ProgramQuery(0),))[0]
    assert failure.output_id == "a"


def test_explicit_output_closure_and_immutable_results() -> None:
    batch = PreparedBatch(failure_program(), (Ref("one"),))
    results = batch.evaluate((ProgramQuery(0), ProgramQuery(Fraction(1, 3))))
    assert all(isinstance(result, QuerySuccess) for result in results)
    assert results[0].values == results[1].values == {"one": Scalar(1)}
    with pytest.raises(TypeError):
        results[0].values["one"] = Scalar(2)
    assert ProgramQuery("1/3").time == Fraction(1, 3)


def test_request_admission_before_evaluation() -> None:
    program = failure_program()
    for time in (True, 0.5, float("inf")):
        with pytest.raises((TypeError, ValueError)):
            ProgramQuery(time)
    with pytest.raises(TypeError):
        ProgramQuery(0, side="left")
    for limit in (0, True, -1):
        with pytest.raises(ValueError):
            BatchLimits(max_queries=limit)
    with pytest.raises(ValueError, match="Unknown"):
        PreparedBatch(program, (Ref("missing"),))
    with pytest.raises(ValueError, match="Repeated"):
        PreparedBatch(program, (Ref("one"), Ref("one")))
    batch = PreparedBatch(program, (Ref("one"),), BatchLimits(max_queries=1))
    with pytest.raises(ValueError, match="admission"):
        batch.evaluate((ProgramQuery(0), ProgramQuery(1)))
    with pytest.raises(TypeError):
        batch.evaluate((ProgramQuery(0), 1))


def test_query_domain_failure_does_not_discard_other_queries() -> None:
    from beatwright.model.ir.signals import QueryDomain
    from beatwright.model.temporal import ClockDomain, Unit

    domain = ClockDomain("local", Unit.MILLISECONDS)
    program = EvaluationProgram(
        "p",
        domains=(domain,),
        signals=(Signal("value", Constant(Scalar(1)), declared_query=QueryDomain("local")),),
        outputs=(Ref("value"),),
    ).prepare()
    outcomes = PreparedBatch(program).evaluate(
        (
            ProgramQuery(0),
            ProgramQuery(domain.at("1/3")),
            ProgramQuery(1),
        )
    )
    assert isinstance(outcomes[0], QueryFailure)
    assert outcomes[0].output_id is None and isinstance(outcomes[0].error, TypeError)
    assert isinstance(outcomes[1], QuerySuccess)
    assert outcomes[1].values == {"value": Scalar(1)}
    assert isinstance(outcomes[2], QueryFailure)


def test_inspection_keeps_ids_operands_and_separate_configuration_identity() -> None:
    from beatwright.model.ir.program_codec import (
        ImportManifest,
        ProgramWireLimits,
        program_fingerprint,
        program_loads,
    )
    from beatwright.model.ir.program_runtime import inspect_program

    program = failure_program()
    first = inspect_program(program)
    assert program_loads(first.author_payload) == program.author
    assert first.author_fingerprint == program_fingerprint(program.author)
    by_id = {instruction.author_id: instruction for instruction in first.instructions}
    assert by_id["bad"].operation == "scalar_math_v1"
    assert by_id["bad"].operands == (("left", by_id["one"].slot), ("right", by_id["zero"].slot))
    assert program.author.signals[by_id["bad"].author_ordinal].id == "bad"
    second = inspect_program(program, limits=ProgramWireLimits(max_signals=200_000))
    assert first.author_fingerprint == second.author_fingerprint
    assert first.configuration_fingerprint != second.configuration_fingerprint
    provenance = ImportManifest("beatwright.curve_document", "original", None, "0" * 64)
    third = inspect_program(program, provenance=provenance)
    assert third.author_fingerprint == first.author_fingerprint
    assert third.configuration_fingerprint != first.configuration_fingerprint
    assert third.provenance == provenance
    assert first.curve_ids == first.binding_ids == first.resolved_placements == ()
