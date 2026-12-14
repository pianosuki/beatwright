"""Strict flat JSON interchange for authored evaluation programs."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Self

from beatwright.model import JsonObject
from beatwright.model.affine import Affine, Point, Space, SpaceMap, Vector
from beatwright.model.curves import ColorSpace, Curve
from beatwright.model.ir import clock_codec as k
from beatwright.model.ir import codec as c
from beatwright.model.ir.clock_codec import ClockWireLimits
from beatwright.model.ir.curves import CurveEntry, identifier
from beatwright.model.ir.signals import (
    _OPERANDS,
    PROGRAM_SEMANTIC_PROFILE,
    Apply,
    Arithmetic,
    BindingRead,
    Coefficients,
    ColorMultiply,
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
    SignalValue,
    Spatial,
    value_type,
)
from beatwright.model.temporal import ClockDomain, Unit

PROGRAM_SCHEMA = "beatwright.evaluation_program"
PROGRAM_SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True)
class ProgramWireLimits(ClockWireLimits):
    """Bound program records, operands, and exact numeric text on the wire."""

    max_spaces: int = 10_000
    max_signals: int = 100_000
    max_outputs: int = 10_000
    max_operand_refs: int = 600_000
    max_source_frames: int = 200_000
    max_exact_digits: int = 1_000_000
    max_text_work_bytes: int = 8_000_000


DEFAULT_PROGRAM_LIMITS = ProgramWireLimits()


@dataclass(frozen=True, slots=True)
class ImportManifest:
    """Record the schema, root IDs, and fingerprint of the imported document."""

    source_schema: str
    curve_document_id: str
    clock_document_id: str | None
    source_fingerprint: str

    def __post_init__(self: Self) -> None:
        if type(self.source_schema) is not str or self.source_schema not in (
            c.SCHEMA,
            k.CLOCK_SCHEMA,
        ):
            raise ValueError("Import manifest requires a supported old schema")
        identifier(self.curve_document_id)
        if self.source_schema == k.CLOCK_SCHEMA:
            if self.clock_document_id is None:
                raise ValueError("Clock import manifest requires a clock root ID")
            identifier(self.clock_document_id)
        elif self.clock_document_id is not None:
            raise ValueError("Curve import manifest cannot contain a clock root ID")
        if (
            type(self.source_fingerprint) is not str
            or len(self.source_fingerprint) != 64
            or any(char not in "0123456789abcdef" for char in self.source_fingerprint)
        ):
            raise ValueError("Import manifest requires a lowercase SHA-256 fingerprint")


@dataclass(frozen=True, slots=True)
class ProgramImport:
    """Pair a converted program with its source identity."""

    program: EvaluationProgram
    manifest: ImportManifest

    def __post_init__(self: Self) -> None:
        if type(self.program) is not EvaluationProgram or type(self.manifest) is not ImportManifest:
            raise TypeError("Program import requires an EvaluationProgram and ImportManifest")


_OPS = {
    cls.version: cls
    for cls in (
        Constant,
        BindingRead,
        ScalarMath,
        ColorMultiply,
        PackVec2,
        Radians,
        Spatial,
        Components,
        Coefficients,
        Compose,
        MatrixMix,
        Apply,
        Inverse,
    )
}
_FIELDS = {
    Constant: "value",
    BindingRead: "binding_id",
    ScalarMath: "operator left right",
    ColorMultiply: "left right",
    PackVec2: "x y",
    Radians: "value",
    Spatial: "value space kind",
    Components: "source destination position pivot angle shear scale",
    Coefficients: "source destination a b c d tx ty",
    Compose: "parent child",
    MatrixMix: "first second progress",
    Apply: "transform value",
    Inverse: "transform minimum_rcond",
}
_ROOT = "schema schema_version semantic_profile id domains curves views tempos placements bindings spaces signals outputs"


def _ref_data(value: Ref, limits: ProgramWireLimits) -> dict[str, str]:
    return {"id": c._text(value.id, limits)}


def _ref(value: object, limits: ProgramWireLimits) -> Ref:
    value = c._object(value, "id")
    return Ref(c._text(value["id"], limits))


def _type_data(value: SignalType, limits: ProgramWireLimits) -> dict[str, str]:
    result = {"kind": value.kind.value}
    if value.source is not None:
        result["source"] = c._text(value.source, limits)
    if value.destination is not None:
        result["destination"] = c._text(value.destination, limits)
    if value.color_space is not None:
        result["color_space"] = value.color_space.value
    return result


def _type(value: object, limits: ProgramWireLimits) -> SignalType:
    if type(value) is not dict:
        raise c.WireError("Expected tagged signal type")
    kind = Kind(c._text(value.get("kind"), limits))
    if kind is Kind.MAP:
        c._object(value, "kind source destination")
        return SignalType(
            kind, c._text(value["source"], limits), c._text(value["destination"], limits)
        )
    if kind in (Kind.POINT, Kind.VECTOR):
        c._object(value, "kind source")
        return SignalType(kind, source=c._text(value["source"], limits))
    if kind is Kind.COLOR:
        c._object(value, "kind color_space")
        return SignalType(kind, color_space=ColorSpace(value["color_space"]))
    value = c._object(value, "kind")
    return SignalType(kind)


def _query_data(value: QueryDomain, limits: ProgramWireLimits) -> dict[str, str]:
    return (
        {"kind": "global"}
        if value.local_domain is None
        else {"kind": "local", "domain": c._text(value.local_domain, limits)}
    )


def _query(value: object, limits: ProgramWireLimits) -> QueryDomain:
    if type(value) is not dict:
        raise c.WireError("Expected tagged query domain")
    if value.get("kind") == "global":
        c._object(value, "kind")
        return QueryDomain()
    if value.get("kind") == "local":
        c._object(value, "kind domain")
        return QueryDomain(c._text(value["domain"], limits))
    raise c.WireError("Unsupported query domain tag")


def _value_data(value: SignalValue, limits: ProgramWireLimits) -> JsonObject:
    if isinstance(value, (Point, Vector)):
        return {
            "type": "point" if isinstance(value, Point) else "vector",
            "x": value.x,
            "y": value.y,
            "space": c._text(value.space.id, limits),
        }
    if isinstance(value, SpaceMap):
        return {
            "type": "map",
            "source": c._text(value.source.id, limits),
            "destination": c._text(value.destination.id, limits),
            "matrix": {
                name: getattr(value.matrix, name) for name in ("a", "b", "c", "d", "tx", "ty")
            },
        }
    return c._value_data(value)


def _value(value: object, spaces: Mapping[str, Space], limits: ProgramWireLimits) -> SignalValue:
    if type(value) is not dict:
        raise c.WireError("Expected tagged signal value")
    tag = value.get("type")
    if tag in ("point", "vector"):
        c._object(value, "type x y space")
        cls = Point if tag == "point" else Vector
        return cls(
            c._number(value["x"]), c._number(value["y"]), spaces[c._text(value["space"], limits)]
        )
    if tag == "map":
        c._object(value, "type source destination matrix")
        matrix = c._object(value["matrix"], "a b c d tx ty")
        return SpaceMap(
            Affine(*(c._number(matrix[name]) for name in ("a", "b", "c", "d", "tx", "ty"))),
            spaces[c._text(value["source"], limits)],
            spaces[c._text(value["destination"], limits)],
        )
    return c._value(value)


def _signal_data(signal: Signal, limits: ProgramWireLimits) -> JsonObject:
    op = signal.operation
    result = {
        "id": c._text(signal.id, limits),
        "op": op.version,
        "context": k._context_data(signal.context, limits),
        "declared_type": None
        if signal.declared_type is None
        else _type_data(signal.declared_type, limits),
        "declared_query": None
        if signal.declared_query is None
        else _query_data(signal.declared_query, limits),
    }
    for name in _FIELDS[type(op)].split():
        value = getattr(op, name)
        if type(value) is Ref:
            result[name] = _ref_data(value, limits)
        elif type(op) is Constant:
            result[name] = _value_data(value, limits)
        elif type(value) in (Kind, Arithmetic):
            result[name] = value.value
        elif type(value) is str:
            result[name] = c._text(value, limits)
        else:
            result[name] = value
    return result


def _signal(value: object, spaces: Mapping[str, Space], limits: ProgramWireLimits) -> Signal:
    if type(value) is not dict:
        raise c.WireError("Expected tagged signal")
    op = value.get("op")
    cls = _OPS.get(op) if isinstance(op, str) else None
    if cls is None:
        raise c.WireError("Unsupported signal operation. Upgrade or migrate explicitly")
    value = c._object(value, "id op context declared_type declared_query " + _FIELDS[cls])
    args: JsonObject = {}
    for name in _FIELDS[cls].split():
        field = value[name]
        if name in _OPERANDS[cls]:
            args[name] = _ref(field, limits)
        elif cls is Constant:
            args[name] = _value(field, spaces, limits)
        elif cls is ScalarMath and name == "operator":
            args[name] = Arithmetic(field)
        elif cls is Spatial and name == "kind":
            args[name] = Kind(field)
        elif cls is Inverse and name == "minimum_rcond":
            args[name] = c._number(field)
        else:
            args[name] = c._text(field, limits)
    return Signal(
        c._text(value["id"], limits),
        cls(**args),
        k._context(value["context"], limits),
        None if value["declared_type"] is None else _type(value["declared_type"], limits),
        None if value["declared_query"] is None else _query(value["declared_query"], limits),
    )


def _inventory(data: JsonObject, limits: ProgramWireLimits) -> None:
    """Bound all root arrays, nested arrays and shared work before construction."""
    table_limits = {
        "domains": limits.max_domains,
        "curves": limits.max_curves,
        "views": limits.max_views,
        "tempos": limits.max_tempos,
        "placements": limits.max_placements,
        "bindings": limits.max_bindings,
        "spaces": limits.max_spaces,
        "signals": limits.max_signals,
        "outputs": limits.max_outputs,
    }
    for name, maximum in table_limits.items():
        c._array(data[name], maximum)
    nested = (
        ("curves", "segments", limits.max_segments),
        ("views", "operations", limits.max_operations),
        ("placements", "offsets", limits.max_offsets),
    )
    for parent, field, maximum in nested:
        total = 0
        for item in data[parent]:
            if type(item) is not dict:
                raise c.WireError("Expected table record")
            target = item.get("at") if parent == "placements" else item
            target = target.get(field) if type(target) is dict else None
            if type(target) is not list:
                raise c.WireError("Expected nested table array")
            total += len(target)
            if total > maximum:
                raise c.WireError(f"Program {field} exceed wire budget")
    events = 0
    for item in data["tempos"]:
        if (
            type(item) is not dict
            or type(item.get("tempos")) is not list
            or type(item.get("meters")) is not list
        ):
            raise c.WireError("Expected tempo event arrays")
        events += len(item["tempos"]) + len(item["meters"])
        if events > limits.max_events:
            raise c.WireError("Program events exceed wire budget")
    frames = 0
    for table in ("curves", "views", "tempos", "placements", "bindings", "signals"):
        for item in data[table]:
            if type(item) is not dict or type(item.get("context")) is not list:
                raise c.WireError("Expected source context array")
            depth = len(item["context"])
            if depth > limits.max_context_depth:
                raise c.WireError("Source context exceeds wire depth budget")
            frames += depth
            if frames > limits.max_source_frames:
                raise c.WireError("Program source frames exceed wire budget")
    refs = 0
    for item in data["signals"]:
        if type(item) is not dict:
            raise c.WireError("Expected tagged signal")
        op = item.get("op")
        cls = _OPS.get(op) if isinstance(op, str) else None
        if cls is None:
            raise c.WireError("Unsupported signal operation. Upgrade or migrate explicitly")
        refs += len(_OPERANDS[cls])
        if refs > limits.max_operand_refs:
            raise c.WireError("Program operand references exceed wire budget")
    text_work = exact_digits = 0
    stack: list[object] = [data]
    while stack:
        value = stack.pop()
        if type(value) is dict:
            stack.extend(value.values())
        elif type(value) is list:
            stack.extend(value)
        elif type(value) is str:
            encoded = value.encode("utf-8")
            if len(encoded) > limits.max_text_bytes:
                raise c.WireError("Text exceeds wire byte budget")
            text_work += len(encoded)
            if text_work > limits.max_text_work_bytes:
                raise c.WireError("Program text work exceeds wire budget")
            if c._INTEGER.fullmatch(value):
                exact_digits += len(value)
                if exact_digits > limits.max_exact_digits:
                    raise c.WireError("Program exact decimal work exceeds wire budget")


def _data(program: EvaluationProgram, limits: ProgramWireLimits) -> JsonObject:
    # Reject oversized in-memory inventories before expanding nested JSON.
    for name, maximum in (
        ("domains", limits.max_domains),
        ("curves", limits.max_curves),
        ("views", limits.max_views),
        ("tempos", limits.max_tempos),
        ("placements", limits.max_placements),
        ("bindings", limits.max_bindings),
        ("spaces", limits.max_spaces),
        ("signals", limits.max_signals),
        ("outputs", limits.max_outputs),
    ):
        if len(getattr(program, name)) > maximum:
            raise c.WireError(f"Program {name} exceed wire budget")
    if sum(len(x.definition.segments) for x in program.curves) > limits.max_segments:
        raise c.WireError("Program segments exceed wire budget")
    if sum(len(x.operations) for x in program.views) > limits.max_operations:
        raise c.WireError("Program operations exceed wire budget")
    if sum(len(x.tempo.tempos) + len(x.tempo.meters) for x in program.tempos) > limits.max_events:
        raise c.WireError("Program events exceed wire budget")
    if sum(len(x.at.offsets) for x in program.placements) > limits.max_offsets:
        raise c.WireError("Program offsets exceed wire budget")
    if (
        sum(
            len(x.context)
            for table in (
                program.curves,
                program.views,
                program.tempos,
                program.placements,
                program.bindings,
                program.signals,
            )
            for x in table
        )
        > limits.max_source_frames
    ):
        raise c.WireError("Program source frames exceed wire budget")
    if sum(len(_OPERANDS[type(x.operation)]) for x in program.signals) > limits.max_operand_refs:
        raise c.WireError("Program operand references exceed wire budget")
    space_ids = {space.id for space in program.spaces}
    for signal in program.signals:
        if type(signal.operation) is Constant:
            result_type = value_type(signal.operation.value)
            for space_id in (result_type.source, result_type.destination):
                if space_id is not None and space_id not in space_ids:
                    raise c.WireError(
                        f"Signal {signal.id!r} constant uses undeclared space {space_id!r}"
                    )
    data = {
        "schema": PROGRAM_SCHEMA,
        "schema_version": PROGRAM_SCHEMA_VERSION,
        "semantic_profile": PROGRAM_SEMANTIC_PROFILE,
        "id": c._text(program.id, limits),
        "domains": [{"id": c._text(x.id, limits), "unit": x.unit.value} for x in program.domains],
        "curves": [
            {
                "id": c._text(x.id, limits),
                "domain": c._text(x.definition.domain.id, limits),
                "default": c._value_data(x.definition.default),
                "segments": [c._segment_data(s, limits) for s in x.definition.segments],
                "context": k._context_data(x.context, limits),
            }
            for x in program.curves
        ],
        "views": [k._view_data(x, limits) for x in program.views],
        "tempos": [k._tempo_data(x, limits) for x in program.tempos],
        "placements": [k._placement_data(x, limits) for x in program.placements],
        "bindings": [k._binding_data(x, limits) for x in program.bindings],
        "spaces": [{"id": c._text(x.id, limits)} for x in program.spaces],
        "signals": [_signal_data(x, limits) for x in program.signals],
        "outputs": [_ref_data(x, limits) for x in program.outputs],
    }
    _inventory(data, limits)
    return data


def program_dumps(
    program: EvaluationProgram, *, limits: ProgramWireLimits = DEFAULT_PROGRAM_LIMITS
) -> str:
    """Encode the author program as canonical JSON within the wire limits."""
    if type(program) is not EvaluationProgram or type(limits) is not ProgramWireLimits:
        raise TypeError("Serialization requires EvaluationProgram and ProgramWireLimits")
    try:
        payload = json.dumps(
            _data(program, limits),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        if len(payload.encode("utf-8")) > limits.max_bytes:
            raise c.WireError("Program exceeds wire byte budget")
        return payload
    except c.WireError:
        raise
    except (ValueError, TypeError, OverflowError, UnicodeError) as error:
        raise c.WireError("Invalid evaluation program: " + str(error)) from error


def program_loads(
    payload: str | bytes, *, limits: ProgramWireLimits = DEFAULT_PROGRAM_LIMITS
) -> EvaluationProgram:
    """Decode a bounded author program and validate its wire schema."""
    if type(payload) not in (str, bytes) or type(limits) is not ProgramWireLimits:
        raise TypeError("Loading requires UTF-8 text/bytes and ProgramWireLimits")
    try:
        raw = payload.encode("utf-8") if isinstance(payload, str) else payload
        if len(raw) > limits.max_bytes:
            raise c.WireError("Program exceeds wire byte budget")
        data = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=c._pairs,
            parse_int=c._JSONInteger,
            parse_float=c._json_float,
            parse_constant=c._constant,
        )
        c._object(data, _ROOT)
        if (
            data["schema"] != PROGRAM_SCHEMA
            or type(data["schema_version"]) is not c._JSONInteger
            or data["schema_version"] != str(PROGRAM_SCHEMA_VERSION)
        ):
            raise c.WireError("Unsupported program author schema. Upgrade or migrate explicitly")
        if data["semantic_profile"] != PROGRAM_SEMANTIC_PROFILE:
            raise c.WireError("Unsupported program semantic profile. Upgrade or migrate explicitly")
        _inventory(data, limits)
        domains = []
        registry = {}
        for item in data["domains"]:
            c._object(item, "id unit")
            domain = ClockDomain(c._text(item["id"], limits), Unit(item["unit"]))
            if domain.id in registry:
                raise c.WireError("Duplicate clock domain declaration")
            registry[domain.id] = domain
            domains.append(domain)
        curves = []
        for item in data["curves"]:
            c._object(item, "id domain default segments context")
            domain = registry[c._text(item["domain"], limits)]
            curves.append(
                CurveEntry(
                    c._text(item["id"], limits),
                    Curve(
                        domain,
                        c._value(item["default"]),
                        tuple(c._segment(s, domain, limits) for s in item["segments"]),
                    ),
                    k._context(item["context"], limits),
                )
            )
        views = tuple(k._view(x, limits, limits.max_operations) for x in data["views"])
        tempos = tuple(k._tempo(x, limits, limits.max_events) for x in data["tempos"])
        placements = tuple(k._placement(x, limits, limits.max_offsets) for x in data["placements"])
        bindings = tuple(k._binding(x, limits) for x in data["bindings"])
        spaces = {}
        for item in data["spaces"]:
            c._object(item, "id")
            space = Space(c._text(item["id"], limits))
            if space.id in spaces:
                raise c.WireError("Duplicate space declaration")
            spaces[space.id] = space
        signals = tuple(_signal(x, spaces, limits) for x in data["signals"])
        outputs = tuple(_ref(x, limits) for x in data["outputs"])
        return EvaluationProgram(
            c._text(data["id"], limits),
            tuple(domains),
            tuple(curves),
            views,
            tempos,
            placements,
            bindings,
            tuple(spaces.values()),
            signals,
            outputs,
        )
    except c.WireError:
        raise
    except (ValueError, TypeError, OverflowError, UnicodeError, KeyError, RecursionError) as error:
        raise c.WireError("Invalid evaluation program: " + str(error)) from error


def program_fingerprint(
    program: EvaluationProgram, *, limits: ProgramWireLimits = DEFAULT_PROGRAM_LIMITS
) -> str:
    """Hash the canonical UTF-8 author program."""
    return hashlib.sha256(program_dumps(program, limits=limits).encode("utf-8")).hexdigest()


def program_import_curves(
    payload: str | bytes, *, limits: ProgramWireLimits = DEFAULT_PROGRAM_LIMITS
) -> ProgramImport:
    """Decode an old curve envelope without writing either source file."""
    if type(limits) is not ProgramWireLimits:
        raise TypeError("Import requires ProgramWireLimits")
    curve_limits = c.WireLimits(
        **{name: getattr(limits, name) for name in c.WireLimits.__dataclass_fields__}
    )
    curves = c.loads(payload, limits=curve_limits)
    program = EvaluationProgram(curves.id, curves.domains, curves.curves)
    program_dumps(program, limits=limits)
    return ProgramImport(
        program,
        ImportManifest(c.SCHEMA, curves.id, None, c.fingerprint(curves, limits=curve_limits)),
    )


def program_import_clocks(
    payload: str | bytes, *, limits: ProgramWireLimits = DEFAULT_PROGRAM_LIMITS
) -> ProgramImport:
    """Decode an old clock envelope and retain both old root identities."""
    if type(limits) is not ProgramWireLimits:
        raise TypeError("Import requires ProgramWireLimits")
    clock_limits = ClockWireLimits(
        **{name: getattr(limits, name) for name in ClockWireLimits.__dataclass_fields__}
    )
    clocks = k.clock_loads(payload, limits=clock_limits)
    program = EvaluationProgram.from_clocks(clocks)
    program_dumps(program, limits=limits)
    return ProgramImport(
        program,
        ImportManifest(
            k.CLOCK_SCHEMA,
            clocks.curves.id,
            clocks.id,
            k.clock_fingerprint(clocks, limits=clock_limits),
        ),
    )
