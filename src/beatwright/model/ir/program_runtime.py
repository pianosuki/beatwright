"""Reference batch queries and inspection of prepared instructions."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from types import MappingProxyType
from typing import Self

from beatwright.model.ir.program_codec import ImportManifest, ProgramWireLimits, program_dumps
from beatwright.model.ir.signals import (
    _OPERANDS,
    PreparedProgram,
    QueryDomain,
    Ref,
    SignalEvaluationError,
    SignalType,
    SignalValue,
)
from beatwright.model.temporal import LocalInstant, Side
from beatwright.model.temporal.clock import Exact, exact

_DEFAULT_WIRE_LIMITS = ProgramWireLimits()


@dataclass(frozen=True, slots=True)
class ProgramQuery:
    """An exact time and an optional side for sampling a discontinuity."""

    time: Exact | LocalInstant
    side: Side | None = None

    def __post_init__(self: Self) -> None:
        if not isinstance(self.time, LocalInstant):
            object.__setattr__(self, "time", exact(self.time, "Batch query global time"))
        if self.side is not None and type(self.side) is not Side:
            raise TypeError("Batch query side requires Side or None")


@dataclass(frozen=True, slots=True)
class QuerySuccess:
    """Output values from one query, with its position in the batch."""

    index: int
    values: Mapping[str, SignalValue]


@dataclass(frozen=True, slots=True)
class QueryFailure:
    """An invalid or failed query and the affected output when known."""

    index: int
    output_id: str | None
    error: SignalEvaluationError | TypeError | ValueError
    output_index: int | None = None


BatchOutcome = QuerySuccess | QueryFailure


@dataclass(frozen=True, slots=True)
class BatchLimits:
    """Cap the query and output counts admitted by a batch."""

    max_queries: int = 4096
    max_outputs: int = 10_000

    def __post_init__(self: Self) -> None:
        if any(
            type(value) is not int or value < 1 for value in (self.max_queries, self.max_outputs)
        ):
            raise ValueError("Batch limits must be positive integers")


@dataclass(frozen=True, slots=True)
class PreparedBatch:
    """Evaluate a fixed selection of program outputs across ordered queries."""

    program: PreparedProgram
    outputs: tuple[Ref, ...] | None = None
    limits: BatchLimits = BatchLimits()
    _parents: Mapping[str, tuple[str, ...]] = field(init=False, repr=False)

    def __post_init__(self: Self) -> None:
        if type(self.program) is not PreparedProgram or type(self.limits) is not BatchLimits:
            raise TypeError("Batch requires PreparedProgram and BatchLimits")
        outputs = self.program.author.outputs if self.outputs is None else tuple(self.outputs)
        if len(outputs) > self.limits.max_outputs:
            raise ValueError("Selected outputs exceed batch admission limit")
        if any(type(output) is not Ref for output in outputs):
            raise TypeError("Batch outputs require Ref values")
        if len({output.id for output in outputs}) != len(outputs):
            raise ValueError("Repeated batch output reference")
        for output in outputs:
            if output.id not in self.program.types:
                raise ValueError(f"Unknown batch output {output.id!r}")
        parents: dict[str, list[str]] = {node.id: [] for node in self.program.order}
        for node in self.program.order:
            for address in _OPERANDS[type(node.operation)]:
                parents[getattr(node.operation, address).id].append(node.id)
        object.__setattr__(self, "outputs", outputs)
        object.__setattr__(
            self,
            "_parents",
            MappingProxyType({key: tuple(value) for key, value in parents.items()}),
        )

    def _affected_output(self: Self, failed_id: str) -> str | None:
        affected: set[str] = set()
        pending = [failed_id]
        while pending:
            node = pending.pop()
            if node not in affected:
                affected.add(node)
                pending.extend(self._parents[node])
        assert self.outputs is not None
        return next((output.id for output in self.outputs if output.id in affected), None)

    def evaluate(self: Self, queries: tuple[ProgramQuery, ...]) -> tuple[BatchOutcome, ...]:
        # Admission bounds do not govern peak memory or exact arithmetic work.
        """Evaluate each query independently and preserve the original result order."""
        if type(queries) is not tuple or any(type(query) is not ProgramQuery for query in queries):
            raise TypeError("Batch queries require a tuple of ProgramQuery records")
        if len(queries) > self.limits.max_queries:
            raise ValueError("Queries exceed batch admission limit")
        outcomes: list[BatchOutcome] = []
        assert self.outputs is not None
        for index, query in enumerate(queries):
            try:
                values = self.program.at(query.time, outputs=self.outputs, side=query.side)
            except SignalEvaluationError as error:
                output_id = self._affected_output(error.signal_id)
                output_index = None if output_id is None else self.outputs.index(Ref(output_id))
                outcomes.append(QueryFailure(index, output_id, error, output_index))
            except (ValueError, TypeError) as error:
                # Rejected query coordinates/domains have no failed instruction.
                outcomes.append(QueryFailure(index, None, error))
            else:
                outcomes.append(QuerySuccess(index, values))
        return tuple(outcomes)


@dataclass(frozen=True, slots=True)
class InstructionDescription:
    """An instruction's author identity, result type, and operand slots."""

    slot: int
    author_id: str
    author_ordinal: int
    operation: str
    result_type: SignalType
    query: QueryDomain | None
    operands: tuple[tuple[str, int], ...]


@dataclass(frozen=True, slots=True)
class ProgramInspection:
    """Inspection metadata with complete author bytes. The description has no executable plan."""

    author_payload: str
    author_fingerprint: str
    configuration_fingerprint: str
    policy: ProgramWireLimits
    provenance: ImportManifest | None
    instructions: tuple[InstructionDescription, ...]
    outputs: tuple[tuple[str, int], ...]
    curve_ids: tuple[str, ...]
    binding_ids: tuple[str, ...]
    resolved_placements: tuple[tuple[str, Fraction, Fraction], ...]
    description_version: int = field(default=1, init=False)


def inspect_program(
    program: PreparedProgram,
    *,
    limits: ProgramWireLimits = _DEFAULT_WIRE_LIMITS,
    provenance: ImportManifest | None = None,
) -> ProgramInspection:
    """Describe the prepared instructions alongside canonical author bytes."""
    if type(program) is not PreparedProgram or type(limits) is not ProgramWireLimits:
        raise TypeError("Inspection requires PreparedProgram and ProgramWireLimits")
    if provenance is not None and type(provenance) is not ImportManifest:
        raise TypeError("Inspection provenance requires ImportManifest or None")
    payload = program_dumps(program.author, limits=limits)
    author_fingerprint = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    # The version describes inspection metadata. The digest identifies the input
    # configuration only and provides no provenance authentication.
    configuration = json.dumps(
        {
            "description_version": 1,
            "author_fingerprint": author_fingerprint,
            "wire_admission_policy": asdict(limits),
            "asserted_provenance": None if provenance is None else asdict(provenance),
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    slots = {node.id: slot for slot, node in enumerate(program.order)}
    ordinals = {node.id: ordinal for ordinal, node in enumerate(program.author.signals)}
    instructions = tuple(
        InstructionDescription(
            slot,
            node.id,
            ordinals[node.id],
            node.operation.version,
            program.types[node.id],
            program.queries[node.id],
            tuple(
                (address, slots[getattr(node.operation, address).id])
                for address in _OPERANDS[type(node.operation)]
            ),
        )
        for slot, node in enumerate(program.order)
    )
    return ProgramInspection(
        payload,
        author_fingerprint,
        hashlib.sha256(configuration.encode("utf-8")).hexdigest(),
        limits,
        provenance,
        instructions,
        tuple((output.id, slots[output.id]) for output in program.author.outputs),
        tuple(entry.id for entry in program.author.curves),
        tuple(binding.id for binding in program.author.bindings),
        tuple(
            (item.author.id, item.clock.start_ms, item.clock.end_ms)
            for item in program.clocks.placements
        ),
    )
