"""Clock author records preserve exact placement and endpoint semantics."""

import json
from dataclasses import replace
from fractions import Fraction

import pytest

from beatwright.model.curves import Curve, Ease, Scalar, SourceSpan, Step, Tween
from beatwright.model.ir import (
    BindingArithmeticError,
    ClockDocument,
    ClockOperationError,
    ClockPlacementError,
    ClockView,
    ClockWireLimits,
    CurveDocument,
    CurveEntry,
    LocalBinding,
    PlacedBinding,
    Placement,
    PreparedLocalBinding,
    PreparedPlacement,
    ReverseOp,
    SourceFrame,
    TempoDefinition,
    TrimOp,
    WireError,
    clock_dumps,
    clock_fingerprint,
    clock_loads,
    dumps,
    loads,
)
from beatwright.model.ir.clocks import ClockOp
from beatwright.model.temporal import (
    ClipClock,
    ClockDomain,
    Instant,
    MeterEvent,
    Side,
    TempoEvent,
    TempoMap,
    Unit,
    ms,
    pulses,
    quarters,
)


def _document(
    *,
    unit: Unit = Unit.MILLISECONDS,
    operations: tuple[ClockOp, ...] = (),
    base: ClipClock | None = None,
    anchor: Instant | None = None,
    tempo: TempoMap | None = None,
) -> ClockDocument:
    source = ClockDomain("source", unit)
    destination = ClockDomain("destination", unit)
    curve = Curve(
        source,
        Scalar(0),
        (
            Step(source.at(5), Scalar(1)),
            Step(source.at(10), Scalar(2)),
            Step(source.at(20), Scalar(3)),
        ),
    )
    curves = CurveDocument("curves", (source, destination), (CurveEntry("property", curve),))
    view = ClockView(
        "view",
        source.id,
        destination.id,
        base or ClipClock(ms(20) if unit is Unit.MILLISECONDS else quarters(20)),
        operations,
    )
    definitions = () if tempo is None else (TempoDefinition("tempo", tempo),)
    placement = Placement(
        "placed", view.id, anchor or Instant(0), None if tempo is None else "tempo"
    )
    return ClockDocument(
        "clocks",
        curves,
        (view,),
        definitions,
        (placement,),
        (LocalBinding("local", "property", "view"), PlacedBinding("global", "property", "placed")),
    )


def test_roundtrip_reverse_terminal_entry_and_explicit_limits() -> None:
    doc = _document(operations=(ReverseOp(),))
    restored = clock_loads(clock_dumps(doc))
    assert restored == doc
    assert clock_fingerprint(restored) == clock_fingerprint(doc)
    bound = restored.prepare().get_local("local")
    destination = restored.curves.domains[1]
    assert bound.at(destination.at(0)) == Scalar(3)
    assert bound.at(destination.at(0), side=Side.RIGHT) == Scalar(2)
    assert bound.at(destination.at(10)) == Scalar(1)
    assert bound.at(destination.at(10), side=Side.LEFT) == Scalar(2)
    assert bound.clock.sample(ms(0)).terminal


def test_reverse_trim_reverse_preserves_endpoint_points_and_limits() -> None:
    operations = (ReverseOp(), TrimOp(ms(8), ms(15)), ReverseOp())
    doc = _document(operations=operations)
    prepared = clock_loads(clock_dumps(doc)).prepare()
    bound = prepared.get_local("local")
    source_curve = prepared.curves.get("property").curve
    destination = doc.curves.domains[1]
    for position in (Fraction(0), Fraction(2), Fraction(5), Fraction(7)):
        for side in (None, Side.LEFT, Side.RIGHT):
            sample = bound.clock.sample(ms(position), side=side)
            expected = source_curve.at(
                doc.curves.domains[0].at(sample.position.value), side=sample.side
            )
            assert bound.at(destination.at(position), side=side) == expected
    assert prepared.view("view").author.operations == operations


def test_invalid_intermediate_operation_reports_author_address() -> None:
    doc = _document(operations=(TrimOp(ms(0), ms(21)), ReverseOp()))
    with pytest.raises(ClockOperationError) as error:
        doc.prepare()
    assert error.value.view_id == "view"
    assert error.value.ordinal == 0
    assert error.value.operation == doc.views[0].operations[0]
    assert clock_loads(clock_dumps(doc)) == doc


def test_domain_identity_and_unique_destination() -> None:
    doc = _document()
    source, destination = doc.curves.domains
    other = ClockDomain("other", source.unit)
    curves = CurveDocument("curves", (source, destination, other), doc.curves.curves)
    with pytest.raises(ValueError, match="source domains differ"):
        ClockDocument(
            "clock",
            curves,
            (ClockView("view", other.id, destination.id, ClipClock(ms(20))),),
            (),
            (),
            (LocalBinding("binding", "property", "view"),),
        )
    with pytest.raises(ValueError, match="Multiple views"):
        ClockDocument(
            "clock",
            doc.curves,
            (doc.views[0], ClockView("other", source.id, destination.id, ClipClock(ms(8)))),
        )
    with pytest.raises(ValueError, match="view destination as source"):
        ClockDocument(
            "clock",
            curves,
            (doc.views[0], ClockView("other", destination.id, other.id, ClipClock(ms(8)))),
        )


def test_ordered_mixed_offsets_and_nonlinear_quarters() -> None:
    tempo = TempoMap(
        tempos=(TempoEvent(0, 500), TempoEvent(1000, 250)),
        extrapolate_before=True,
        extrapolate_after=True,
    )
    source = ClockDomain("source", Unit.QUARTERS)
    destination = ClockDomain("destination", Unit.QUARTERS)
    curves = CurveDocument(
        "curves",
        (source, destination),
        (CurveEntry("property", Curve(source, Scalar(0), (Step(source.at(1), Scalar(1)),))),),
    )
    view = ClockView("view", "source", "destination", ClipClock(quarters(1)))
    first = Placement("first", "view", Instant(750, (quarters(1), ms(100))), "tempo")
    second = Placement("second", "view", Instant(750, (ms(100), quarters(1))), "tempo")
    doc = ClockDocument(
        "clock",
        curves,
        (view,),
        (TempoDefinition("tempo", tempo),),
        (first, second),
        (PlacedBinding("a", "property", "first"), PlacedBinding("b", "property", "second")),
    )
    restored = clock_loads(clock_dumps(doc)).prepare()
    assert restored.placement("first").clock.start_ms == 1225
    assert restored.placement("second").clock.start_ms == 1175
    assert restored.placement("second").clock.end_ms == 1425
    assert restored.get_placed("b").at(1425) == Scalar(1)
    assert not restored.placement("second").clock.visible(1425)


def test_musical_anchor_needs_tempo_and_zero_pulse_needs_meter() -> None:
    with pytest.raises(ClockPlacementError):
        _document(anchor=Instant(0, (quarters(1),))).prepare()
    tempo = TempoMap(tempos=(TempoEvent(0, 500),), extrapolate_before=True, extrapolate_after=True)
    with pytest.raises(ClockPlacementError, match="meter"):
        _document(anchor=Instant(0, (pulses(0),)), tempo=tempo).prepare()


def test_strict_outer_nested_json_and_exact_strings() -> None:
    big = 2**60 + 1
    doc = _document(anchor=Instant(big))
    payload = clock_dumps(doc)
    assert str(big) in payload
    assert clock_loads(payload).placements[0].at.anchor_ms == big
    with pytest.raises(WireError, match="Duplicate"):
        clock_loads(
            payload.replace('"schema_version":1', '"schema_version":1,"schema_version":1', 1)
        )
    data = json.loads(payload)
    data["placements"][0]["at"]["anchor_ms"]["numerator"] = big
    with pytest.raises(WireError, match="canonical decimal integer string"):
        clock_loads(json.dumps(data))
    data = json.loads(payload)
    data["views"][0]["operations"] = [{"op": "reverse_v2", "source": None}]
    with pytest.raises(WireError, match="Unsupported clock operation"):
        clock_loads(json.dumps(data))
    with pytest.raises(WireError, match="offsets"):
        clock_dumps(
            _document(anchor=Instant(0, (ms(1), ms(2)))), limits=ClockWireLimits(max_offsets=1)
        )


def test_meter_event_integers_are_strings() -> None:
    tempo = TempoMap(
        tempos=(TempoEvent(0, 500),),
        meters=(MeterEvent(0, 7, 8),),
        extrapolate_before=True,
        extrapolate_after=True,
    )
    data = json.loads(clock_dumps(_document(tempo=tempo)))
    assert data["tempos"][0]["meters"][0]["numerator"] == "7"
    assert data["tempos"][0]["meters"][0]["denominator"] == "8"


def test_clock_limits_do_not_widen_the_original_curve_codec_boundary() -> None:
    doc = _document()
    limits = ClockWireLimits()
    assert clock_loads(clock_dumps(doc, limits=limits), limits=limits) == doc
    with pytest.raises(TypeError):
        dumps(doc.curves, limits=limits)
    with pytest.raises(TypeError):
        loads(dumps(doc.curves), limits=limits)


def test_quarter_placement_samples_across_tempo_change() -> None:
    tempo = TempoMap(
        tempos=(TempoEvent(0, 500), TempoEvent(1000, 250)),
        extrapolate_before=True,
        extrapolate_after=True,
    )
    doc = _document(
        unit=Unit.QUARTERS, base=ClipClock(quarters(1)), anchor=Instant(750), tempo=tempo
    )
    source = doc.curves.domains[0]
    entry = replace(
        doc.curves.curves[0],
        definition=Curve(source, Scalar(0), (Step(source.at(Fraction(1, 2)), Scalar(1)),)),
    )
    doc = replace(doc, curves=replace(doc.curves, curves=(entry,)))
    prepared = clock_loads(clock_dumps(doc)).prepare()
    placed = prepared.get_placed("global")
    assert placed.clock.end_ms == 1125
    assert placed.at(999) == Scalar(0)
    assert placed.at(1000) == Scalar(1)
    assert placed.at(1001) == Scalar(1)


def _budget_document() -> ClockDocument:
    tempo = TempoMap(
        tempos=(TempoEvent(0, 500), TempoEvent(1000, 250)),
        extrapolate_before=True,
        extrapolate_after=True,
    )
    doc = _document(
        operations=(ReverseOp(), ReverseOp()), anchor=Instant(0, (ms(1), ms(2))), tempo=tempo
    )
    source = doc.curves.domains[0]
    second = ClockDomain("second", Unit.MILLISECONDS)
    curves = replace(doc.curves, domains=(*doc.curves.domains, second))
    view = ClockView(
        "other_view", source.id, second.id, ClipClock(ms(10)), (ReverseOp(), ReverseOp())
    )
    placement = Placement("other_placement", view.id, Instant(0, (ms(3), ms(4))), "other_tempo")
    return replace(
        doc,
        curves=curves,
        views=(*doc.views, view),
        tempos=(*doc.tempos, TempoDefinition("other_tempo", tempo)),
        placements=(*doc.placements, placement),
    )


@pytest.mark.parametrize(
    ("name", "bound"),
    [
        ("max_views", 1),
        ("max_tempos", 1),
        ("max_placements", 1),
        ("max_bindings", 1),
        ("max_operations", 3),
        ("max_events", 3),
        ("max_offsets", 3),
    ],
)
def test_aggregate_wire_limits_in_both_directions(name: str, bound: int) -> None:
    doc = _budget_document()
    if name == "max_operations":
        sizes = [len(view.operations) for view in doc.views]
    elif name == "max_events":
        sizes = [len(item.tempo.tempos) + len(item.tempo.meters) for item in doc.tempos]
    elif name == "max_offsets":
        sizes = [len(item.at.offsets) for item in doc.placements]
    else:
        sizes = [1] * len(getattr(doc, name.removeprefix("max_")))
    assert max(sizes) <= bound < sum(sizes)
    limits = ClockWireLimits(**{name: bound})
    with pytest.raises(WireError):
        clock_dumps(doc, limits=limits)
    with pytest.raises(WireError):
        clock_loads(clock_dumps(doc), limits=limits)


def test_all_references_and_duplicate_record_ids_even_when_unused() -> None:
    doc = _document()
    with pytest.raises(ValueError, match="Duplicate views"):
        replace(doc, views=(*doc.views, doc.views[0]))
    with pytest.raises(ValueError, match="Duplicate placements"):
        replace(doc, placements=(*doc.placements, doc.placements[0]))
    with pytest.raises(ValueError, match="Duplicate binding"):
        replace(doc, bindings=(*doc.bindings, doc.bindings[0]))
    with pytest.raises(ValueError, match="unknown view"):
        replace(doc, placements=(replace(doc.placements[0], view_id="missing"),))
    with pytest.raises(ValueError, match="unknown curve"):
        replace(doc, bindings=(LocalBinding("bad", "missing", "view"),))
    with pytest.raises(ValueError, match="unknown view"):
        replace(doc, bindings=(LocalBinding("bad", "property", "missing"),))
    with pytest.raises(ValueError, match="unknown placement"):
        replace(doc, bindings=(PlacedBinding("bad", "property", "missing"),))
    tempo = TempoMap(tempos=(TempoEvent(0, 500),), extrapolate_before=True, extrapolate_after=True)
    with pytest.raises(ValueError, match="Duplicate tempos"):
        replace(doc, tempos=(TempoDefinition("tempo", tempo), TempoDefinition("tempo", tempo)))
    with pytest.raises(ValueError, match="unknown tempo"):
        replace(doc, placements=(replace(doc.placements[0], tempo_id="missing"),))
    expanded = _budget_document()
    with pytest.raises(ClockOperationError):
        replace(
            expanded,
            views=(
                expanded.views[0],
                replace(expanded.views[1], operations=(TrimOp(ms(1), ms(30)),)),
            ),
        ).prepare()


def test_unused_placement_and_direct_prepared_constructors_validate() -> None:
    doc = _document()
    with pytest.raises(ClockPlacementError):
        replace(
            doc,
            placements=(*doc.placements, Placement("unused", "view", Instant(0, (quarters(0),)))),
        ).prepare()
    prepared = doc.prepare()
    with pytest.raises(ValueError, match="view does not match"):
        PreparedPlacement(replace(doc.placements[0], view_id="other"), prepared.view("view"), None)
    with pytest.raises(ValueError, match="references do not match"):
        PreparedLocalBinding(
            replace(doc.bindings[0], view_id="other"),
            prepared.curves.get("property"),
            prepared.view("view"),
            doc.curves.domains[1],
        )


def test_bound_arithmetic_preserves_separate_binding_and_curve_provenance() -> None:
    doc = _document()
    source = doc.curves.domains[0]
    tween = Tween(
        source.at(0), source.at(1), Scalar(0), Scalar(1), Ease.IN_QUINT, SourceSpan("curve.py", 7)
    )
    curve_entry = CurveEntry(
        "property",
        Curve(source, Scalar(0), (tween,)),
        (SourceFrame("curve", SourceSpan("curve.py", 2)),),
    )
    binding = LocalBinding(
        "local", "property", "view", (SourceFrame("binding", SourceSpan("scene.py", 9)),)
    )
    doc = replace(doc, curves=replace(doc.curves, curves=(curve_entry,)), bindings=(binding,))
    bound = doc.prepare().get_local("local")
    with pytest.raises(BindingArithmeticError) as failure:
        bound.at(doc.curves.domains[1].at(Fraction(1, 10**5000)))
    assert failure.value.binding_id == "local"
    assert failure.value.curve_id == "property"
    assert failure.value.binding_context == binding.context
    assert failure.value.curve_context == curve_entry.context
    assert failure.value.arithmetic.source == tween.source
