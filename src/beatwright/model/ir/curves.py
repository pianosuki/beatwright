"""Named curve records, independent of renderers and prepared storage."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Self

from beatwright.model.curves import (
    Curve,
    CurveArithmeticError,
    CurveConflict,
    PreparedCurve,
    SourceSpan,
)
from beatwright.model.curves.diagnostics import path_text
from beatwright.model.curves.values import Value
from beatwright.model.temporal import ClockDomain, LocalInstant, Side

AUTHOR_SCHEMA_VERSION = 1
SEMANTIC_PROFILE = "beatwright.curves_v1"
PREPARED_FORMAT_VERSION = 1


def identifier(value: str) -> str:
    """Validate a stable, nonempty UTF-8 identifier for an author record."""
    if (
        type(value) is not str
        or not value
        or value.strip() != value
        or any(ord(c) < 32 or 127 <= ord(c) < 160 for c in value)
    ):
        raise ValueError("IR identity must be nonempty text without controls or surrounding space")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError("IR identity must be valid UTF-8 text") from error
    return value


@dataclass(frozen=True, slots=True)
class SourceFrame:
    """One explicit helper/instance context, outermost frame first."""

    label: str
    source: SourceSpan

    def __post_init__(self: Self) -> None:
        identifier(self.label)
        if type(self.source) is not SourceSpan:
            raise TypeError("Source context requires a SourceSpan")


@dataclass(frozen=True, slots=True)
class CurveEntry[T: Value]:
    """A curve with its author ID and contextual source frames."""

    id: str
    definition: Curve[T]
    context: tuple[SourceFrame, ...] = ()

    def __post_init__(self: Self) -> None:
        identifier(self.id)
        if type(self.definition) is not Curve:
            raise TypeError("Curve entry requires an unprepared Curve definition")
        context = tuple(self.context)
        if any(type(frame) is not SourceFrame for frame in context):
            raise TypeError("Curve context must contain SourceFrame values")
        object.__setattr__(self, "context", context)


class DocumentConflict(ValueError):
    """Overlapping curve writers with the owning record's source context."""

    def __init__(self: Self, entry: CurveEntry[Value], cause: CurveConflict) -> None:
        self.curve_id = entry.id
        self.context = entry.context
        self.conflict = cause
        super().__init__(f"Curve {path_text(entry.id)}: {cause}")


class DocumentArithmeticError(ArithmeticError):
    """A curve arithmetic failure associated with its author record."""

    def __init__(self: Self, entry: CurveEntry[Value], cause: CurveArithmeticError) -> None:
        self.curve_id = entry.id
        self.context = entry.context
        self.arithmetic = cause
        super().__init__(f"Curve {path_text(entry.id)}: {cause}")


@dataclass(frozen=True, slots=True)
class PreparedEntry[T: Value]:
    """A validated curve with its author ID and source context intact."""

    author: CurveEntry[T]
    curve: PreparedCurve[T] = field(init=False)
    author_ordinals: tuple[int, ...] = field(init=False)

    def __post_init__(self: Self) -> None:
        if type(self.author) is not CurveEntry:
            raise TypeError("Prepared entry requires a CurveEntry")
        try:
            prepared = self.author.definition.prepare()
        except CurveConflict as error:
            raise DocumentConflict(self.author, error) from error
        ordinals = tuple(
            sorted(
                range(len(self.author.definition.segments)),
                key=lambda i: self.author.definition.segments[i].start.value,
            )
        )
        object.__setattr__(self, "curve", prepared)
        object.__setattr__(self, "author_ordinals", ordinals)

    def at(self: Self, time: LocalInstant, *, side: Side = Side.RIGHT) -> T:
        """Sample an instant and attach the curve context to any arithmetic failure."""
        try:
            return self.curve.at(time, side=side)
        except CurveArithmeticError as error:
            raise DocumentArithmeticError(self.author, error) from error


@dataclass(frozen=True, slots=True)
class CurveDocument:
    """A registry of curve definitions and their declared clock domains."""

    id: str
    domains: tuple[ClockDomain, ...]
    curves: tuple[CurveEntry[Value], ...]

    def __post_init__(self: Self) -> None:
        identifier(self.id)
        domains, curves = tuple(self.domains), tuple(self.curves)
        registry = {}
        for domain in domains:
            if type(domain) is not ClockDomain:
                raise TypeError("Document domains must be ClockDomain values")
            identifier(domain.id)
            if domain.id in registry:
                raise ValueError(f"Duplicate clock domain declaration for {path_text(domain.id)}")
            registry[domain.id] = domain
        ids = set()
        for entry in curves:
            if type(entry) is not CurveEntry:
                raise TypeError("Document curves must be CurveEntry values")
            if entry.id in ids:
                raise ValueError(f"Duplicate curve identity {path_text(entry.id)}")
            ids.add(entry.id)
            domain = entry.definition.domain
            if domain.id not in registry:
                raise ValueError(f"Undeclared clock domain {path_text(domain.id)}")
            if registry[domain.id] != domain:
                raise ValueError(f"Contradictory clock domain {path_text(domain.id)}")
        object.__setattr__(self, "domains", domains)
        object.__setattr__(self, "curves", curves)

    def prepare(self: Self) -> PreparedDocument:
        """Validate curve writes and index prepared curves by ID."""
        return PreparedDocument(self)


@dataclass(frozen=True, slots=True)
class PreparedDocument:
    """The prepared curve registry used for signal evaluation."""

    author: CurveDocument
    entries: tuple[PreparedEntry[Value], ...] = field(init=False)
    format_version: int = field(default=PREPARED_FORMAT_VERSION, init=False)

    def __post_init__(self: Self) -> None:
        if type(self.author) is not CurveDocument:
            raise TypeError("Prepared document requires a CurveDocument")
        object.__setattr__(self, "entries", tuple(PreparedEntry(e) for e in self.author.curves))

    def get(self: Self, curve_id: str) -> PreparedEntry[Value]:
        """Look up a prepared curve by author ID."""
        for entry in self.entries:
            if entry.author.id == curve_id:
                return entry
        raise KeyError(curve_id)
