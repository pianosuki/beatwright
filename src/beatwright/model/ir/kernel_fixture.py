"""Encode resolved exact-time programs for the Rust evaluator fixture.

Copy prepared data without sampling curves. The fixture has its own wire format.
"""

from __future__ import annotations

import hashlib
import json
import struct
from collections.abc import Collection
from dataclasses import asdict
from fractions import Fraction
from typing import cast

from beatwright.model.affine import AffineError, Point, SpaceMap, Vector
from beatwright.model.curves import Angle, Color, Scalar, Step, Tween, Vec2
from beatwright.model.ir.clocks import BindingArithmeticError, LocalBinding
from beatwright.model.ir.curves import identifier
from beatwright.model.ir.program_runtime import (
    PreparedBatch,
    ProgramQuery,
    QueryFailure,
    QuerySuccess,
    inspect_program,
)
from beatwright.model.ir.signals import (
    Apply,
    Arithmetic,
    BindingRead,
    Coefficients,
    ColorMultiply,
    Components,
    Compose,
    Constant,
    Inverse,
    MatrixMix,
    PackVec2,
    PreparedProgram,
    QueryDomain,
    Radians,
    Ref,
    ScalarMath,
    SignalEvaluationError,
    Spatial,
)
from beatwright.model.temporal import ClockDomain, LocalInstant, TimeDomainError, Unit


class FixtureError(ValueError):
    """The experimental consumer does not admit this program or request."""


def fixture_policy() -> dict[str, int]:
    """Return a fresh description of the fixed experimental admission policy."""
    return {
        "max_plan_bytes": 8_388_608,
        "max_batch_bytes": 8_388_608,
        "max_instructions": 100_000,
        "max_curves": 10_000,
        "max_clocks": 10_000,
        "max_bindings": 10_000,
        "max_steps": 100_000,
        "max_outputs": 10_000,
        "max_queries": 4096,
        "max_selected_outputs": 10_000,
        "max_source_frames": 200_000,
        "max_text_bytes": 4096,
        "max_exact_bits": 4096,
        "max_intermediate_bits": 16_384,
        "max_result_values": 100_000,
        "max_instruction_evaluations": 1_000_000,
        "max_result_bytes": 8_388_608,
    }


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _rational(value: Fraction) -> dict[str, str]:
    if max(value.numerator.bit_length(), value.denominator.bit_length()) > 4096:
        raise FixtureError("Exact input exceeds experimental 4096-bit admission")
    return {"numerator": str(value.numerator), "denominator": str(value.denominator)}


def _bits(value: float) -> str:
    return struct.pack(">d", value).hex()


def fixture_value(value: object) -> dict[str, object]:
    """Keep finite f64 tags and signed zero across Python, Rust and JavaScript."""
    if type(value) is Scalar:
        return {"type": "scalar", "bits": _bits(value.value)}
    if type(value) is Vec2:
        return {"type": "vec2", "x": _bits(value.x), "y": _bits(value.y)}
    if type(value) is Angle:
        return {"type": "angle", "radians": _bits(value.radians)}
    if type(value) is Color:
        return {
            "type": "color",
            **{name: _bits(getattr(value, name)) for name in ("r", "g", "b", "a")},
            "space": value.space.value,
        }
    if isinstance(value, (Point, Vector)):
        return {
            "type": "point" if isinstance(value, Point) else "vector",
            "space": value.space.id,
            "x": _bits(value.x),
            "y": _bits(value.y),
        }
    if isinstance(value, SpaceMap):
        return {
            "type": "map",
            "source": value.source.id,
            "destination": value.destination.id,
            **{
                name: _bits(getattr(value.matrix, name))
                for name in ("a", "b", "c", "d", "tx", "ty")
            },
        }
    raise FixtureError(f"Unsupported experimental value tag {type(value).__name__}")


def lower_fixture(program: PreparedProgram) -> str:
    """Lower every record and reject features the fixture cannot represent."""
    return lower_fixture_with_identity(program)[0]


def lower_fixture_with_identity(program: PreparedProgram) -> tuple[str, str]:
    """Return the plan and the fingerprint of the author bytes embedded in it."""
    if type(program) is not PreparedProgram:
        raise TypeError("Experimental lowering requires PreparedProgram")
    inspection = inspect_program(program)
    author = program.author
    source = json.loads(inspection.author_payload)
    curves = []
    for entry, raw in zip(author.curves, source["curves"], strict=True):
        curve = entry.definition
        if type(curve.default) not in (Scalar, Vec2, Angle, Color) or any(
            type(step) not in (Step, Tween) for step in curve.segments
        ):
            raise FixtureError(
                f"Curve {entry.id!r}: experimental consumer supports typed steps and tweens only"
            )
        steps: list[dict[str, object]] = []
        tweens: list[dict[str, object]] = []
        for ordinal in sorted(
            range(len(curve.segments)), key=lambda i: curve.segments[i].start.value
        ):
            segment = curve.segments[ordinal]
            if isinstance(segment, Step):
                steps.append(
                    {
                        "start": _rational(segment.start.value),
                        "value": fixture_value(segment.value),
                        "source": raw["segments"][ordinal]["source"],
                    }
                )
            else:
                tweens.append(
                    {
                        "start": _rational(segment.start.value),
                        "end": _rational(segment.end.value),
                        "from": fixture_value(segment.from_value),
                        "to": fixture_value(segment.to_value),
                        "ease": segment.ease.value,
                        "source": raw["segments"][ordinal]["source"],
                        "ordinal": ordinal,
                    }
                )
        curves.append(
            {
                "id": entry.id,
                "domain": curve.domain.id,
                "default": fixture_value(curve.default),
                "steps": steps,
                "context": raw["context"],
            }
        )
        # Step-only plans omit the tweens field.
        if tweens:
            curves[-1]["tweens"] = tweens
    views = {view.id: view for view in author.views}
    clocks = []
    for item, raw in zip(program.clocks.placements, source["placements"], strict=True):
        placed, clip = item.clock, item.clock.clip
        view = views[item.author.view_id]
        clocks.append(
            {
                "id": item.author.id,
                "source_domain": view.source_domain,
                "destination_domain": view.destination_domain,
                "start_ms": _rational(placed.start_ms),
                "end_ms": _rational(placed.end_ms),
                "duration": _rational(clip.duration.value),
                "source_start": _rational(clip.source_start),
                "source_rate": _rational(clip.source_rate),
                "source_extent": _rational(cast("Fraction", clip.source_extent)),
                "start_side": clip.start_side.value,
                "end_side": clip.end_side.value,
                "context": raw["context"],
            }
        )
        if clip.duration.unit is Unit.QUARTERS:
            clocks[-1].update(unit="quarters", tempo=item.author.tempo_id)
    instructions = []
    for node, description in zip(program.order, inspection.instructions, strict=True):
        op = node.operation
        if type(op) not in (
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
        ):
            raise FixtureError(
                f"Signal {node.id!r}: unsupported experimental operation {op.version}"
            )
        row = {
            "slot": description.slot,
            "id": node.id,
            "ordinal": description.author_ordinal,
            "op": description.operation,
            "type": asdict(description.result_type),
            "query": None if description.query is None else asdict(description.query),
            "operands": [
                {"address": address, "slot": slot} for address, slot in description.operands
            ],
            "context": source["signals"][description.author_ordinal]["context"],
        }
        if isinstance(op, Constant):
            row["constant"] = fixture_value(op.value)
        elif isinstance(op, BindingRead):
            row["binding"] = op.binding_id
        elif isinstance(op, ScalarMath):
            row["operator"] = op.operator.value
        elif isinstance(op, Spatial):
            row.update(space=op.space, kind=op.kind.value)
        elif isinstance(op, (Components, Coefficients)):
            row.update(source=op.source, destination=op.destination)
        elif isinstance(op, Inverse):
            row["minimum_rcond"] = _bits(op.minimum_rcond)
        instructions.append(row)
    data = {
        "format": "beatwright.exact_fixture",
        "version": 1,
        "profile": "beatwright.signals_v1",
        "policy": fixture_policy(),
        "author_payload": inspection.author_payload,
        "author_sha256": inspection.author_fingerprint,
        "spaces": [space.id for space in author.spaces],
        "domains": source["domains"],
        "curves": curves,
        "clocks": clocks,
        "bindings": [
            {
                "id": item.id,
                "curve": item.curve_id,
                **(
                    {"kind": "local_v1", "view": item.view_id}
                    if isinstance(item, LocalBinding)
                    else {"clock": item.placement_id}
                ),
                "context": raw["context"],
            }
            for item, raw in zip(author.bindings, source["bindings"], strict=True)
        ],
        "instructions": instructions,
        "outputs": [{"id": name, "slot": slot} for name, slot in inspection.outputs],
    }
    if any(type(node.operation) is Components for node in program.order):
        data["numerical_profile"] = "beatwright.libm_0_2_16_v1"
    extended_clocks = bool(
        author.tempos
        or any(domain.unit is Unit.QUARTERS for domain in author.domains)
        or any(type(binding) is LocalBinding for binding in author.bindings)
        or any(
            node.declared_query is not None and node.declared_query.local_domain is not None
            for node in author.signals
        )
    )
    if extended_clocks:
        data["clock_profile"] = "beatwright.exact_clocks_v1"
        # Programs using extended clocks have additional limits.
        for count, name, bound in (
            (len(author.views), "max_views", 10_000),
            (len(author.tempos), "max_tempos", 10_000),
            (sum(len(row.operations) for row in author.views), "max_clock_operations", 100_000),
            (
                sum(len(row.tempo.tempos) + len(row.tempo.meters) for row in author.tempos),
                "max_tempo_events",
                100_000,
            ),
            (
                sum(len(row.at.offsets) for row in author.placements),
                "max_placement_offsets",
                100_000,
            ),
        ):
            if count > bound:
                raise FixtureError(f"Experimental clock profile exceeds {name}")
    if author.tempos:
        data["tempos"] = source["tempos"]
    if any(type(binding) is LocalBinding for binding in author.bindings):
        data["local_clocks"] = [
            {
                "id": item.author.id,
                "source_domain": item.author.source_domain,
                "destination_domain": item.author.destination_domain,
                "unit": item.clock.duration.unit.value,
                "duration": _rational(item.clock.duration.value),
                "source_start": _rational(item.clock.source_start),
                "source_rate": _rational(item.clock.source_rate),
                "source_extent": _rational(cast("Fraction", item.clock.source_extent)),
                "start_side": item.clock.start_side.value,
                "end_side": item.clock.end_side.value,
                "context": raw["context"],
            }
            for item, raw in zip(program.clocks.views, source["views"], strict=True)
        ]
    policy = data["policy"]
    counts: tuple[tuple[Collection[object], str], ...] = (
        (instructions, "max_instructions"),
        (curves, "max_curves"),
        (clocks, "max_clocks"),
        (data["bindings"], "max_bindings"),
        (data["outputs"], "max_outputs"),
    )
    for entries, limit_name in counts:
        if len(entries) > policy[limit_name]:
            raise FixtureError(f"Experimental plan exceeds {limit_name}")
    if (
        sum(len(curve["steps"]) + len(curve.get("tweens", ())) for curve in curves)
        > policy["max_steps"]
    ):
        raise FixtureError("Experimental plan exceeds max_steps")
    frames = sum(
        len(row["context"])
        for table in ("curves", "views", "placements", "bindings", "signals", "tempos")
        for row in source[table]
    )
    if frames > policy["max_source_frames"]:
        raise FixtureError("Experimental plan exceeds max_source_frames")
    payload = _json(data)
    if len(payload.encode("utf-8")) > policy["max_plan_bytes"]:
        raise FixtureError("Experimental plan exceeds max_plan_bytes")
    return payload, inspection.author_fingerprint


def fixture_batch(
    program: PreparedProgram,
    queries: tuple[ProgramQuery, ...],
    *,
    outputs: tuple[Ref, ...] | None = None,
) -> str:
    """Encode exact coordinates and leave query-domain rejection to each query."""
    batch = PreparedBatch(program, outputs)
    if type(queries) is not tuple or any(type(query) is not ProgramQuery for query in queries):
        raise TypeError("Experimental queries require a tuple of ProgramQuery records")
    selected = batch.outputs
    assert selected is not None
    policy = fixture_policy()
    if len(queries) > policy["max_queries"]:
        raise FixtureError("Experimental batch exceeds max_queries")
    if len(queries) * len(selected) > policy["max_result_values"]:
        raise FixtureError("Experimental batch exceeds max_result_values")
    by_id = {row.author_id: row for row in inspect_program(program).instructions}
    pending = [by_id[output.id].slot for output in selected]
    rows = tuple(by_id.values())
    needed = set()
    while pending:
        slot = pending.pop()
        if slot not in needed:
            needed.add(slot)
            pending.extend(index for _, index in rows[slot].operands)
    if len(queries) * len(needed) > policy["max_instruction_evaluations"]:
        raise FixtureError("Experimental batch exceeds max_instruction_evaluations")
    encoded = []
    for query in queries:
        local = isinstance(query.time, LocalInstant)
        instant = cast("LocalInstant", query.time) if local else None
        if instant is not None and (
            type(query.time) is not LocalInstant or type(instant.domain) is not ClockDomain
        ):
            raise FixtureError(
                "Experimental local queries require exact LocalInstant and ClockDomain records"
            )
        if instant is not None:
            domain = instant.domain
            try:
                domain_size = len(domain.id.encode("utf-8"))
            except UnicodeEncodeError as error:
                raise FixtureError("Experimental query domain must be valid UTF-8") from error
            if domain_size > policy["max_text_bytes"]:
                raise FixtureError("Experimental query domain exceeds max_text_bytes")
            try:
                identifier(domain.id)
            except ValueError as error:
                raise FixtureError(f"Experimental query domain: {error}") from error
        row = {
            "kind": "local" if local else "global",
            "time": _rational(
                instant.value if instant is not None else cast("Fraction", query.time)
            ),
            "side": None if query.side is None else query.side.value,
        }
        if instant is not None:
            row.update(domain=domain.id, unit=domain.unit.value)
        encoded.append(row)
    payload = _json(
        {
            "format": "beatwright.exact_batch",
            "version": 1,
            "outputs": [ref.id for ref in selected],
            "queries": encoded,
        }
    )
    if len(payload.encode("utf-8")) > policy["max_batch_bytes"]:
        raise FixtureError("Experimental batch exceeds max_batch_bytes")
    return payload


def reference_fixture(
    program: PreparedProgram,
    queries: tuple[ProgramQuery, ...],
    *,
    outputs: tuple[Ref, ...] | None = None,
) -> str:
    """Map reference outcomes to the experimental diagnostic contract.

    PreparedBatch evaluates every query. Unknown reference failures propagate unchanged.
    """
    plan_payload = lower_fixture(program)
    fixture_batch(program, queries, outputs=outputs)
    data = json.loads(plan_payload)
    slots = {row["id"]: row["slot"] for row in data["instructions"]}
    contexts = {row["id"]: row["context"] for row in data["instructions"]}
    bindings = {row["id"]: row for row in data["bindings"]}
    placements = {row["id"]: row for row in data["clocks"]}
    local_clocks = {row["id"]: row for row in data.get("local_clocks", ())}

    def binding_frames(binding: dict[str, object]) -> list[dict[str, object]]:
        local = binding.get("kind") == "local_v1"
        owner = local_clocks[binding["view"]] if local else placements[binding["clock"]]
        return [
            {
                "category": "binding",
                "detail": "local_v1" if local else "placed_v1",
                "author_id": binding["id"],
                "context": binding["context"],
            },
            {
                "category": "view" if local else "placement",
                "detail": "clock_view_v1" if local else "placed_clock_v1",
                "author_id": owner["id"],
                "context": owner["context"],
            },
        ]

    batch = PreparedBatch(program, outputs)
    results: list[dict[str, object]] = []
    response = {
        "format": "beatwright.exact_result",
        "version": 1,
        "author_sha256": data["author_sha256"],
        "plan_sha256": hashlib.sha256(plan_payload.encode("utf-8")).hexdigest(),
        "results": results,
    }
    used_bytes = len(_json(response).encode("utf-8"))
    max_bytes = fixture_policy()["max_result_bytes"]

    def append_result(row: dict[str, object]) -> None:
        nonlocal used_bytes
        used_bytes += len(_json(row).encode("utf-8")) + bool(results)
        if used_bytes > max_bytes:
            raise FixtureError("Experimental result exceeds max_result_bytes")
        results.append(row)

    # Request admission above validates the whole batch first. Evaluating one
    # query at a time lets result admission stop before retaining later outcomes.
    for index, query in enumerate(queries):
        outcome = batch.evaluate((query,))[0]
        if isinstance(outcome, QuerySuccess):
            append_result(
                {
                    "query_index": index,
                    "status": "success",
                    "values": [
                        {"output": name, "value": fixture_value(value)}
                        for name, value in outcome.values.items()
                    ],
                }
            )
            continue
        assert isinstance(outcome, QueryFailure)
        error = outcome.error
        cause = []
        signal_id = slot = op = None
        context = []
        if isinstance(error, SignalEvaluationError):
            signal_id, slot, op = error.signal_id, slots[error.signal_id], error.operation
            context = contexts[signal_id]
            cause.append(
                {
                    "category": "signal_evaluation",
                    "detail": op,
                    "author_id": signal_id,
                    "context": context,
                }
            )
            if isinstance(error.cause, TimeDomainError):
                category = "time_domain"
                node = program.order[slot]
                if type(node.operation) is not BindingRead:
                    raise error
                binding = bindings[node.operation.binding_id]
                cause.extend(binding_frames(binding))
                cause.extend(
                    [
                        {
                            "category": category,
                            "detail": str(error.cause),
                            "author_id": None,
                            "context": [],
                        },
                    ]
                )
            elif isinstance(error.cause, BindingArithmeticError):
                arithmetic = error.cause.arithmetic
                if type(arithmetic.segment) is not Tween:
                    raise error
                category = "curve_arithmetic"
                binding = bindings[error.cause.binding_id]
                curve = next(row for row in data["curves"] if row["id"] == error.cause.curve_id)
                entry = next(row for row in program.author.curves if row.id == curve["id"])
                ordinal = next(
                    i
                    for i, segment in enumerate(entry.definition.segments)
                    if segment is arithmetic.segment
                )
                segment = next(row for row in curve["tweens"] if row["ordinal"] == ordinal)
                reason = arithmetic.__cause__
                if type(reason) is not ArithmeticError or str(reason) not in (
                    "Interior easing evaluation exceeded the finite f64 unit range",
                    "Interior easing progress or weight underflowed f64",
                    "Curve interpolation produced a nonfinite f64",
                ):
                    raise error
                cause.extend(binding_frames(binding))
                cause.extend(
                    [
                        {
                            "category": "curve",
                            "detail": "curve_v1",
                            "author_id": curve["id"],
                            "context": curve["context"],
                        },
                        {
                            "category": "segment",
                            "detail": "tween_v1",
                            "author_id": None,
                            "context": [],
                            "ordinal": ordinal,
                            "source": segment["source"],
                        },
                        {
                            "category": category,
                            "detail": str(reason),
                            "author_id": None,
                            "context": [],
                        },
                    ]
                )
            elif isinstance(error.cause, AffineError):
                category = error.cause.code
                cause.append(
                    {
                        "category": category,
                        "detail": f"{error.cause.operation}: {error.cause.detail}",
                        "author_id": None,
                        "context": [],
                    }
                )
            elif type(program.order[slot].operation) is ScalarMath:
                operation = program.order[slot].operation
                reason = error.cause
                if type(reason) is ArithmeticError and str(reason) == (
                    "Scalar operation produced a nonfinite f64"
                ):
                    category = "nonfinite_result"
                    detail = str(reason)
                elif (
                    type(reason) is ZeroDivisionError
                    and operation.operator is Arithmetic.DIVIDE
                    and str(reason) in ("float division by zero", "division by zero")
                ):
                    category = "division_by_zero"
                    detail = "float division by zero"
                else:
                    raise error
                cause.append(
                    {"category": category, "detail": detail, "author_id": None, "context": []}
                )
            elif (
                type(program.order[slot].operation) is MatrixMix
                and type(error.cause) is ValueError
                and str(error.cause) == "mix progress must be in [0,1]"
            ):
                category = "value_domain"
                cause.append(
                    {
                        "category": category,
                        "detail": str(error.cause),
                        "author_id": None,
                        "context": [],
                    }
                )
            else:
                raise error
        else:
            if type(error) is not TypeError:
                raise error
            category = "query_domain"
            if (
                isinstance(query.time, LocalInstant)
                and query.time.domain not in program.author.domains
            ):
                if str(error) != "Query uses an undeclared or contradictory clock domain":
                    raise error
                detail = "Unknown or contradictory local domain"
            else:
                assert batch.outputs is not None
                actual = (
                    QueryDomain(query.time.domain.id)
                    if isinstance(query.time, LocalInstant)
                    else QueryDomain()
                )
                constrained = next(
                    (
                        output
                        for output in batch.outputs
                        if program.queries[output.id] is not None
                        and program.queries[output.id] != actual
                    ),
                    None,
                )
                if constrained is None:
                    raise error
                expected = program.queries[constrained.id]
                if expected is None:
                    raise FixtureError("Constrained output requires a declared query") from error
                if str(error) != f"Signal {constrained.id!r} requires query {expected}":
                    raise error
                detail = (
                    "Selected output requires global milliseconds"
                    if expected.local_domain is None
                    else f"Selected output requires local domain: {expected.local_domain}"
                )
            cause.append({"category": category, "detail": detail, "author_id": None, "context": []})
        append_result(
            {
                "query_index": index,
                "status": "failure",
                "failure": {
                    "category": category,
                    "output": outcome.output_id,
                    "output_index": outcome.output_index,
                    "signal_id": signal_id,
                    "slot": slot,
                    "op": op,
                    "context": context,
                    "cause": cause,
                },
            }
        )
    payload = _json(response)
    if len(payload.encode("utf-8")) > max_bytes:
        raise FixtureError("Experimental result exceeds max_result_bytes")
    return payload
