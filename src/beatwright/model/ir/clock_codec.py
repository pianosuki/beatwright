"""Strict exact JSON transport for authored clocks, placements and bindings."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from fractions import Fraction
from typing import cast

from beatwright.model import JsonObject
from beatwright.model.ir import codec as c
from beatwright.model.ir.clocks import (
    CLOCK_SCHEMA_VERSION,
    CLOCK_SEMANTIC_PROFILE,
    Binding,
    ClockDocument,
    ClockOp,
    ClockView,
    LocalBinding,
    PlacedBinding,
    Placement,
    RetimeOp,
    ReverseOp,
    TempoDefinition,
    TrimOp,
)
from beatwright.model.ir.curves import SourceFrame
from beatwright.model.temporal import (
    ClipClock,
    Duration,
    Instant,
    MeterEvent,
    Side,
    TempoEvent,
    TempoMap,
    Unit,
)

CLOCK_SCHEMA = "beatwright.clock_document"


@dataclass(frozen=True, slots=True)
class ClockWireLimits(c.WireLimits):
    """Bound the number of clock records and operations in the wire format."""

    max_views: int = 10_000
    max_tempos: int = 10_000
    max_placements: int = 10_000
    max_bindings: int = 100_000
    max_operations: int = 100_000
    max_events: int = 100_000
    max_offsets: int = 100_000


DEFAULT_CLOCK_LIMITS = ClockWireLimits()


def _context_data(context: tuple[SourceFrame, ...], limits: ClockWireLimits) -> list[JsonObject]:
    if len(context) > limits.max_context_depth:
        raise c.WireError("Source context exceeds wire depth budget")
    return [
        {"label": c._text(f.label, limits), "source": c._span_data(f.source, limits)}
        for f in context
    ]


def _context(value: object, limits: ClockWireLimits) -> tuple[SourceFrame, ...]:
    result = []
    for frame in c._array(value, limits.max_context_depth):
        frame = c._object(frame, "label source")
        source = c._span(frame["source"], limits)
        if source is None:
            raise c.WireError("Context frames require a source span")
        result.append(SourceFrame(c._text(frame["label"], limits), source))
    return tuple(result)


def _duration_data(duration: Duration, limits: ClockWireLimits) -> JsonObject:
    return {"unit": duration.unit.value, "value": c._rational_data(duration.value, limits)}


def _duration(value: object, limits: ClockWireLimits) -> Duration:
    value = c._object(value, "unit value")
    return Duration(c._rational(value["value"], limits), Unit(value["unit"]))


def _instant_data(instant: Instant, limits: ClockWireLimits) -> JsonObject:
    return {
        "anchor_ms": c._rational_data(instant.anchor_ms, limits),
        "offsets": [_duration_data(x, limits) for x in instant.offsets],
    }


def _instant(value: object, limits: ClockWireLimits, remaining: int) -> Instant:
    value = c._object(value, "anchor_ms offsets")
    return Instant(
        c._rational(value["anchor_ms"], limits),
        tuple(_duration(x, limits) for x in c._array(value["offsets"], remaining)),
    )


def _operation_data(op: ClockOp, limits: ClockWireLimits) -> JsonObject:
    data = {"source": c._span_data(op.source, limits)}
    if isinstance(op, TrimOp):
        return {
            **data,
            "op": "trim_v1",
            "start": _duration_data(op.start, limits),
            "end": _duration_data(op.end, limits),
        }
    if isinstance(op, ReverseOp):
        return {**data, "op": "reverse_v1"}
    return {
        **data,
        "op": "retime_v1",
        "speed": c._rational_data(cast("Fraction", op.speed), limits),
    }


def _operation(value: object, limits: ClockWireLimits) -> ClockOp:
    if type(value) is not dict:
        raise c.WireError("Expected a tagged clock operation")
    match value.get("op"):
        case "trim_v1":
            c._object(value, "op start end source")
            return TrimOp(
                _duration(value["start"], limits),
                _duration(value["end"], limits),
                c._span(value["source"], limits),
            )
        case "reverse_v1":
            c._object(value, "op source")
            return ReverseOp(c._span(value["source"], limits))
        case "retime_v1":
            c._object(value, "op speed source")
            return RetimeOp(c._rational(value["speed"], limits), c._span(value["source"], limits))
    raise c.WireError("Unsupported clock operation. Upgrade or migrate explicitly")


def _view_data(view: ClockView, limits: ClockWireLimits) -> JsonObject:
    base = view.base
    return {
        "id": c._text(view.id, limits),
        "source_domain": c._text(view.source_domain, limits),
        "destination_domain": c._text(view.destination_domain, limits),
        "base": {
            "duration": _duration_data(base.duration, limits),
            "source_start": c._rational_data(base.source_start, limits),
            "source_rate": c._rational_data(base.source_rate, limits),
            "source_extent": c._rational_data(cast("Fraction", base.source_extent), limits),
            "start_side": base.start_side.value,
            "end_side": base.end_side.value,
        },
        "operations": [_operation_data(op, limits) for op in view.operations],
        "context": _context_data(view.context, limits),
    }


def _view(value: object, limits: ClockWireLimits, remaining: int) -> ClockView:
    value = c._object(value, "id source_domain destination_domain base operations context")
    base = c._object(
        value["base"], "duration source_start source_rate source_extent start_side end_side"
    )
    clock = ClipClock(
        _duration(base["duration"], limits),
        c._rational(base["source_start"], limits),
        c._rational(base["source_rate"], limits),
        c._rational(base["source_extent"], limits),
        Side(base["start_side"]),
        Side(base["end_side"]),
    )
    return ClockView(
        c._text(value["id"], limits),
        c._text(value["source_domain"], limits),
        c._text(value["destination_domain"], limits),
        clock,
        tuple(_operation(x, limits) for x in c._array(value["operations"], remaining)),
        _context(value["context"], limits),
    )


def _tempo_data(definition: TempoDefinition, limits: ClockWireLimits) -> JsonObject:
    tempo = definition.tempo
    return {
        "id": c._text(definition.id, limits),
        "tempos": [
            {
                "at_ms": c._rational_data(e.at_ms, limits),
                "quarter_ms": c._rational_data(e.quarter_ms, limits),
            }
            for e in tempo.tempos
        ],
        "meters": [
            {
                "at_ms": c._rational_data(e.at_ms, limits),
                "numerator": c._integer_text(e.numerator, limits),
                "denominator": c._integer_text(e.denominator, limits),
            }
            for e in tempo.meters
        ],
        "extrapolate_before": tempo.extrapolate_before,
        "extrapolate_after": tempo.extrapolate_after,
        "context": _context_data(definition.context, limits),
    }


def _tempo(value: object, limits: ClockWireLimits, remaining: int) -> TempoDefinition:
    value = c._object(value, "id tempos meters extrapolate_before extrapolate_after context")
    tempos = c._array(value["tempos"], remaining)
    meters = c._array(value["meters"], remaining - len(tempos))
    if (
        type(value["extrapolate_before"]) is not bool
        or type(value["extrapolate_after"]) is not bool
    ):
        raise c.WireError("Tempo extrapolation policies must be booleans")
    tempo_events = []
    for event in tempos:
        event = c._object(event, "at_ms quarter_ms")
        tempo_events.append(
            TempoEvent(
                c._rational(event["at_ms"], limits), c._rational(event["quarter_ms"], limits)
            )
        )
    meter_events = []
    for event in meters:
        event = c._object(event, "at_ms numerator denominator")
        meter_events.append(
            MeterEvent(
                c._rational(event["at_ms"], limits),
                c._integer(event["numerator"], limits),
                c._integer(event["denominator"], limits),
            )
        )
    return TempoDefinition(
        c._text(value["id"], limits),
        TempoMap(
            tempos=tuple(tempo_events),
            meters=tuple(meter_events),
            extrapolate_before=value["extrapolate_before"],
            extrapolate_after=value["extrapolate_after"],
        ),
        _context(value["context"], limits),
    )


def _placement_data(placement: Placement, limits: ClockWireLimits) -> JsonObject:
    return {
        "id": c._text(placement.id, limits),
        "view_id": c._text(placement.view_id, limits),
        "at": _instant_data(placement.at, limits),
        "tempo_id": None if placement.tempo_id is None else c._text(placement.tempo_id, limits),
        "context": _context_data(placement.context, limits),
    }


def _placement(value: object, limits: ClockWireLimits, remaining: int) -> Placement:
    value = c._object(value, "id view_id at tempo_id context")
    tempo_id = value["tempo_id"]
    return Placement(
        c._text(value["id"], limits),
        c._text(value["view_id"], limits),
        _instant(value["at"], limits, remaining),
        None if tempo_id is None else c._text(tempo_id, limits),
        _context(value["context"], limits),
    )


def _binding_data(binding: Binding, limits: ClockWireLimits) -> JsonObject:
    data = {
        "id": c._text(binding.id, limits),
        "curve_id": c._text(binding.curve_id, limits),
        "context": _context_data(binding.context, limits),
    }
    if isinstance(binding, LocalBinding):
        return {**data, "kind": "local_v1", "view_id": c._text(binding.view_id, limits)}
    return {**data, "kind": "placed_v1", "placement_id": c._text(binding.placement_id, limits)}


def _binding(value: object, limits: ClockWireLimits) -> Binding:
    if type(value) is not dict:
        raise c.WireError("Expected a tagged binding")
    match value.get("kind"):
        case "local_v1":
            c._object(value, "kind id curve_id view_id context")
            return LocalBinding(
                c._text(value["id"], limits),
                c._text(value["curve_id"], limits),
                c._text(value["view_id"], limits),
                _context(value["context"], limits),
            )
        case "placed_v1":
            c._object(value, "kind id curve_id placement_id context")
            return PlacedBinding(
                c._text(value["id"], limits),
                c._text(value["curve_id"], limits),
                c._text(value["placement_id"], limits),
                _context(value["context"], limits),
            )
    raise c.WireError("Unsupported binding kind. Upgrade or migrate explicitly")


def clock_dumps(document: ClockDocument, *, limits: ClockWireLimits = DEFAULT_CLOCK_LIMITS) -> str:
    """Encode a clock document as canonical JSON within the wire limits."""
    if type(document) is not ClockDocument or type(limits) is not ClockWireLimits:
        raise TypeError("Serialization requires ClockDocument and ClockWireLimits")
    if (
        len(document.views) > limits.max_views
        or len(document.tempos) > limits.max_tempos
        or len(document.placements) > limits.max_placements
        or len(document.bindings) > limits.max_bindings
    ):
        raise c.WireError("Clock inventory exceeds wire budget")
    if sum(len(v.operations) for v in document.views) > limits.max_operations:
        raise c.WireError("Clock operations exceed wire budget")
    if sum(len(t.tempo.tempos) + len(t.tempo.meters) for t in document.tempos) > limits.max_events:
        raise c.WireError("Clock events exceed wire budget")
    if sum(len(p.at.offsets) for p in document.placements) > limits.max_offsets:
        raise c.WireError("Clock offsets exceed wire budget")
    data = {
        "schema": CLOCK_SCHEMA,
        "schema_version": CLOCK_SCHEMA_VERSION,
        "semantic_profile": CLOCK_SEMANTIC_PROFILE,
        "id": c._text(document.id, limits),
        "curves": c._document_data(document.curves, limits),
        "views": [_view_data(x, limits) for x in document.views],
        "tempos": [_tempo_data(x, limits) for x in document.tempos],
        "placements": [_placement_data(x, limits) for x in document.placements],
        "bindings": [_binding_data(x, limits) for x in document.bindings],
    }
    payload = json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    if len(payload.encode("utf-8")) > limits.max_bytes:
        raise c.WireError("Document exceeds wire byte budget")
    return payload


def clock_loads(
    payload: str | bytes, *, limits: ClockWireLimits = DEFAULT_CLOCK_LIMITS
) -> ClockDocument:
    """Decode a bounded JSON clock document and validate its wire schema."""
    if type(payload) not in (str, bytes) or type(limits) is not ClockWireLimits:
        raise TypeError("Loading requires UTF-8 text/bytes and ClockWireLimits")
    try:
        raw = payload.encode("utf-8") if isinstance(payload, str) else payload
        if len(raw) > limits.max_bytes:
            raise c.WireError("Document exceeds wire byte budget")
        data = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=c._pairs,
            parse_int=c._JSONInteger,
            parse_float=c._json_float,
            parse_constant=c._constant,
        )
        c._object(
            data,
            "schema schema_version semantic_profile id curves views tempos placements bindings",
        )
        if (
            data["schema"] != CLOCK_SCHEMA
            or type(data["schema_version"]) is not c._JSONInteger
            or data["schema_version"] != str(CLOCK_SCHEMA_VERSION)
        ):
            raise c.WireError("Unsupported clock author schema. Upgrade or migrate explicitly")
        if data["semantic_profile"] != CLOCK_SEMANTIC_PROFILE:
            raise c.WireError("Unsupported clock semantic profile. Upgrade or migrate explicitly")
        curves = c._document_from_data(data["curves"], limits)
        raw_views = c._array(data["views"], limits.max_views)
        raw_tempos = c._array(data["tempos"], limits.max_tempos)
        raw_placements = c._array(data["placements"], limits.max_placements)
        raw_bindings = c._array(data["bindings"], limits.max_bindings)
        operations_remaining = limits.max_operations
        views = []
        for value in raw_views:
            view = _view(value, limits, operations_remaining)
            operations_remaining -= len(view.operations)
            views.append(view)
        events_remaining = limits.max_events
        tempos = []
        for value in raw_tempos:
            tempo = _tempo(value, limits, events_remaining)
            events_remaining -= len(tempo.tempo.tempos) + len(tempo.tempo.meters)
            tempos.append(tempo)
        offsets_remaining = limits.max_offsets
        placements = []
        for value in raw_placements:
            placement = _placement(value, limits, offsets_remaining)
            offsets_remaining -= len(placement.at.offsets)
            placements.append(placement)
        return ClockDocument(
            c._text(data["id"], limits),
            curves,
            tuple(views),
            tuple(tempos),
            tuple(placements),
            tuple(_binding(x, limits) for x in raw_bindings),
        )
    except c.WireError:
        raise
    except (ValueError, TypeError, OverflowError, RecursionError) as error:
        raise c.WireError("Invalid clock document: " + str(error)) from error


def clock_fingerprint(
    document: ClockDocument, *, limits: ClockWireLimits = DEFAULT_CLOCK_LIMITS
) -> str:
    """Hash the canonical UTF-8 clock document."""
    return hashlib.sha256(clock_dumps(document, limits=limits).encode("utf-8")).hexdigest()
