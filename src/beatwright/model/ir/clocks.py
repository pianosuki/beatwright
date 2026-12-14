"""Versioned authored clocks and bindings over the existing temporal evaluators."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Self

from beatwright.model.curves import (
    BoundLocalCurve,
    BoundPlacedCurve,
    CurveArithmeticError,
    SourceSpan,
)
from beatwright.model.curves.diagnostics import path_text
from beatwright.model.curves.values import Value
from beatwright.model.ir.curves import (
    CurveDocument,
    CurveEntry,
    PreparedDocument,
    PreparedEntry,
    SourceFrame,
    identifier,
)
from beatwright.model.temporal import (
    ClipClock,
    ClockDomain,
    Duration,
    Instant,
    LocalInstant,
    PlacedClock,
    Side,
    TempoMap,
    TimeDomainError,
)
from beatwright.model.temporal.clock import Exact

CLOCK_SCHEMA_VERSION = 1
CLOCK_SEMANTIC_PROFILE = "beatwright.clocks_v1"
CLOCK_PREPARED_FORMAT_VERSION = 1


def _context(value: tuple[SourceFrame, ...]) -> tuple[SourceFrame, ...]:
    result = tuple(value)
    if any(type(frame) is not SourceFrame for frame in result):
        raise TypeError("Clock source context must contain SourceFrame values")
    return result


@dataclass(frozen=True, slots=True)
class TrimOp:
    """Select a subinterval using durations on the view clock."""

    start: Duration
    end: Duration
    source: SourceSpan | None = None

    def __post_init__(self: Self) -> None:
        if type(self.start) is not Duration or type(self.end) is not Duration:
            raise TypeError("Trim requires Duration coordinates")
        if self.source is not None and type(self.source) is not SourceSpan:
            raise TypeError("Trim source must be a SourceSpan or None")


@dataclass(frozen=True, slots=True)
class ReverseOp:
    """Traverse the current view from its end to its start."""

    source: SourceSpan | None = None

    def __post_init__(self: Self) -> None:
        if self.source is not None and type(self.source) is not SourceSpan:
            raise TypeError("Reverse source must be a SourceSpan or None")


@dataclass(frozen=True, slots=True)
class RetimeOp:
    """Scale the current view's playback speed by an exact factor."""

    speed: Exact
    source: SourceSpan | None = None

    def __post_init__(self: Self) -> None:
        from beatwright.model.temporal.clock import exact

        object.__setattr__(self, "speed", exact(self.speed, "Clip speed"))
        if self.source is not None and type(self.source) is not SourceSpan:
            raise TypeError("Retime source must be a SourceSpan or None")


ClockOp = TrimOp | ReverseOp | RetimeOp


@dataclass(frozen=True, slots=True)
class ClockView:
    """Map one local clock to another through ordered edit operations."""

    id: str
    source_domain: str
    destination_domain: str
    base: ClipClock
    operations: tuple[ClockOp, ...] = ()
    context: tuple[SourceFrame, ...] = ()

    def __post_init__(self: Self) -> None:
        for value in (self.id, self.source_domain, self.destination_domain):
            identifier(value)
        if type(self.base) is not ClipClock:
            raise TypeError("Clock view base must be a ClipClock")
        operations = tuple(self.operations)
        if any(type(op) not in (TrimOp, ReverseOp, RetimeOp) for op in operations):
            raise TypeError("Clock view requires versioned operations")
        object.__setattr__(self, "operations", operations)
        object.__setattr__(self, "context", _context(self.context))


@dataclass(frozen=True, slots=True)
class TempoDefinition:
    """Give a tempo map an ID that placements can reference."""

    id: str
    tempo: TempoMap
    context: tuple[SourceFrame, ...] = ()

    def __post_init__(self: Self) -> None:
        identifier(self.id)
        if type(self.tempo) is not TempoMap:
            raise TypeError("Tempo definition requires a TempoMap")
        object.__setattr__(self, "context", _context(self.context))


@dataclass(frozen=True, slots=True)
class Placement:
    """Anchor a clock view to project time, optionally through a tempo map."""

    id: str
    view_id: str
    at: Instant
    tempo_id: str | None = None
    context: tuple[SourceFrame, ...] = ()

    def __post_init__(self: Self) -> None:
        identifier(self.id)
        identifier(self.view_id)
        if type(self.at) is not Instant:
            raise TypeError("Placement requires a symbolic Instant")
        if self.tempo_id is not None:
            identifier(self.tempo_id)
        object.__setattr__(self, "context", _context(self.context))


@dataclass(frozen=True, slots=True)
class LocalBinding:
    """Bind a curve to a view for queries in the destination domain."""

    id: str
    curve_id: str
    view_id: str
    context: tuple[SourceFrame, ...] = ()

    def __post_init__(self: Self) -> None:
        identifier(self.id)
        identifier(self.curve_id)
        identifier(self.view_id)
        object.__setattr__(self, "context", _context(self.context))


@dataclass(frozen=True, slots=True)
class PlacedBinding:
    """Bind a curve to a placement for queries in global milliseconds."""

    id: str
    curve_id: str
    placement_id: str
    context: tuple[SourceFrame, ...] = ()

    def __post_init__(self: Self) -> None:
        identifier(self.id)
        identifier(self.curve_id)
        identifier(self.placement_id)
        object.__setattr__(self, "context", _context(self.context))


Binding = LocalBinding | PlacedBinding


class ClockOperationError(ValueError):
    """A clock edit failed at a known position in the operation list."""

    def __init__(
        self: Self, view: ClockView, ordinal: int, operation: ClockOp, cause: Exception
    ) -> None:
        self.view_id = view.id
        self.context = view.context
        self.ordinal = ordinal
        self.operation = operation
        self.source = operation.source
        self.cause = cause
        super().__init__(f"Clock view {path_text(view.id)} operation {ordinal}: {cause}")


class ClockPlacementError(ValueError):
    """A placement could not resolve its project-time window."""

    def __init__(self: Self, placement: Placement, cause: Exception) -> None:
        self.placement_id = placement.id
        self.context = placement.context
        self.cause = cause
        super().__init__(f"Placement {path_text(placement.id)}: {cause}")


class BindingArithmeticError(ArithmeticError):
    """Sampling failed, with source context for both the curve and binding."""

    def __init__(
        self: Self, binding: Binding, curve: CurveEntry[Value], cause: CurveArithmeticError
    ) -> None:
        self.binding_id = binding.id
        self.curve_id = curve.id
        self.binding_context = binding.context
        self.curve_context = curve.context
        self.arithmetic = cause
        super().__init__(f"Binding {path_text(binding.id)} curve {path_text(curve.id)}: {cause}")


@dataclass(frozen=True, slots=True)
class ClockDocument:
    """Author records for clock views, tempo maps, placements, and bindings."""

    id: str
    curves: CurveDocument
    views: tuple[ClockView, ...] = ()
    tempos: tuple[TempoDefinition, ...] = ()
    placements: tuple[Placement, ...] = ()
    bindings: tuple[Binding, ...] = ()

    def __post_init__(self: Self) -> None:
        identifier(self.id)
        if type(self.curves) is not CurveDocument:
            raise TypeError("Clock document requires a CurveDocument")
        for name, kind in (
            ("views", ClockView),
            ("tempos", TempoDefinition),
            ("placements", Placement),
        ):
            values = tuple(getattr(self, name))
            if any(type(item) is not kind for item in values):
                raise TypeError(f"Clock document {name} must contain {kind.__name__} values")
            if len({item.id for item in values}) != len(values):
                raise ValueError(f"Duplicate {name} identity")
            object.__setattr__(self, name, values)
        bindings = tuple(self.bindings)
        if any(type(item) not in (LocalBinding, PlacedBinding) for item in bindings):
            raise TypeError("Clock document bindings must be local or placed")
        if len({item.id for item in bindings}) != len(bindings):
            raise ValueError("Duplicate binding identity")
        object.__setattr__(self, "bindings", bindings)
        domains = {domain.id: domain for domain in self.curves.domains}
        curves = {entry.id: entry for entry in self.curves.curves}
        views = {view.id: view for view in self.views}
        placements = {placement.id: placement for placement in self.placements}
        tempos = {tempo.id: tempo for tempo in self.tempos}
        destinations: set[str] = set()
        for view in self.views:
            source = domains.get(view.source_domain)
            destination = domains.get(view.destination_domain)
            if source is None or destination is None:
                raise ValueError(f"Clock view {path_text(view.id)} references an undeclared domain")
            if source == destination or source.unit is not destination.unit:
                raise ValueError(
                    f"Clock view {path_text(view.id)} requires distinct same-unit domains"
                )
            if view.base.duration.unit is not source.unit:
                raise ValueError(f"Clock view {path_text(view.id)} base has a mismatched unit")
            if destination.id in destinations:
                raise ValueError(f"Multiple views define destination {path_text(destination.id)}")
            destinations.add(destination.id)
        for view in self.views:
            if view.source_domain in destinations:
                raise ValueError(
                    f"Clock view {path_text(view.id)} uses a view destination as source"
                )
        for placement in self.placements:
            if placement.view_id not in views:
                raise ValueError(f"Placement {path_text(placement.id)} references an unknown view")
            if placement.tempo_id is not None and placement.tempo_id not in tempos:
                raise ValueError(f"Placement {path_text(placement.id)} references an unknown tempo")
        for binding in bindings:
            curve = curves.get(binding.curve_id)
            if curve is None:
                raise ValueError(f"Binding {path_text(binding.id)} references an unknown curve")
            if isinstance(binding, LocalBinding):
                candidate_view = views.get(binding.view_id)
            else:
                referenced_placement = placements.get(binding.placement_id)
                if referenced_placement is None:
                    raise ValueError(
                        f"Binding {path_text(binding.id)} references an unknown placement"
                    )
                candidate_view = views[referenced_placement.view_id]
            if candidate_view is None:
                raise ValueError(f"Binding {path_text(binding.id)} references an unknown view")
            if curve.definition.domain.id != candidate_view.source_domain:
                raise ValueError(
                    f"Binding {path_text(binding.id)} curve and view source domains differ"
                )

    def prepare(self: Self) -> PreparedClockDocument:
        """Resolve clock operations and references for evaluation."""
        return PreparedClockDocument(self)


@dataclass(frozen=True, slots=True)
class PreparedClockView:
    """A view with its edits applied and both clock domains resolved."""

    author: ClockView
    clock: ClipClock = field(init=False)

    def __post_init__(self: Self) -> None:
        if type(self.author) is not ClockView:
            raise TypeError("Prepared clock view requires a ClockView")
        clock = self.author.base
        for ordinal, op in enumerate(self.author.operations):
            try:
                if isinstance(op, TrimOp):
                    clock = clock.trim(start=op.start, end=op.end)
                elif isinstance(op, ReverseOp):
                    clock = clock.reverse()
                elif isinstance(op, RetimeOp):
                    clock = clock.retime(speed=op.speed)
            except (ValueError, TypeError, TimeDomainError) as error:
                raise ClockOperationError(self.author, ordinal, op, error) from error
        object.__setattr__(self, "clock", clock)


@dataclass(frozen=True, slots=True)
class PreparedPlacement:
    """A placement with its exact global start and end resolved."""

    author: Placement
    view: PreparedClockView
    tempo_definition: TempoDefinition | None
    clock: PlacedClock = field(init=False)

    def __post_init__(self: Self) -> None:
        if type(self.author) is not Placement or type(self.view) is not PreparedClockView:
            raise TypeError("Prepared placement requires a Placement and PreparedClockView")
        if self.author.view_id != self.view.author.id:
            raise ValueError("Prepared placement view does not match its author reference")
        if (self.tempo_definition is None) != (self.author.tempo_id is None) or (
            self.tempo_definition is not None
            and (
                type(self.tempo_definition) is not TempoDefinition
                or self.tempo_definition.id != self.author.tempo_id
            )
        ):
            raise ValueError("Prepared placement tempo does not match its author reference")
        try:
            clock = self.view.clock.place(
                at=self.author.at,
                tempo=None if self.tempo_definition is None else self.tempo_definition.tempo,
            )
        except (ValueError, TypeError, TimeDomainError) as error:
            raise ClockPlacementError(self.author, error) from error
        object.__setattr__(self, "clock", clock)


@dataclass(frozen=True, slots=True)
class PreparedLocalBinding[T: Value]:
    """A curve ready to evaluate in a view's destination domain."""

    author: LocalBinding
    curve_entry: PreparedEntry[T]
    view: PreparedClockView
    destination: ClockDomain
    bound: BoundLocalCurve[T] = field(init=False)

    def __post_init__(self: Self) -> None:
        if (
            type(self.author) is not LocalBinding
            or type(self.curve_entry) is not PreparedEntry
            or type(self.view) is not PreparedClockView
            or type(self.destination) is not ClockDomain
        ):
            raise TypeError("Prepared local binding requires matching author and prepared records")
        if (
            self.author.curve_id != self.curve_entry.author.id
            or self.author.view_id != self.view.author.id
            or self.curve_entry.author.definition.domain.id != self.view.author.source_domain
            or self.destination.id != self.view.author.destination_domain
        ):
            raise ValueError("Prepared local binding references do not match")
        object.__setattr__(
            self,
            "bound",
            self.curve_entry.curve.bind(self.view.clock, destination=self.destination),
        )

    @property
    def clock(self: Self) -> ClipClock:
        """Return the edited clock used by this local binding."""
        return self.view.clock

    def at(self: Self, time: LocalInstant, *, side: Side | None = None) -> T:
        """Map a destination instant to a source value."""
        try:
            return self.bound.at(time, side=side)
        except CurveArithmeticError as error:
            raise BindingArithmeticError(self.author, self.curve_entry.author, error) from error


@dataclass(frozen=True, slots=True)
class PreparedPlacedBinding[T: Value]:
    """A curve ready to evaluate through a global placement."""

    author: PlacedBinding
    curve_entry: PreparedEntry[T]
    placement: PreparedPlacement
    bound: BoundPlacedCurve[T] = field(init=False)

    def __post_init__(self: Self) -> None:
        if (
            type(self.author) is not PlacedBinding
            or type(self.curve_entry) is not PreparedEntry
            or type(self.placement) is not PreparedPlacement
        ):
            raise TypeError("Prepared placed binding requires matching author and prepared records")
        if (
            self.author.curve_id != self.curve_entry.author.id
            or self.author.placement_id != self.placement.author.id
            or self.curve_entry.author.definition.domain.id
            != self.placement.view.author.source_domain
        ):
            raise ValueError("Prepared placed binding references do not match")
        object.__setattr__(self, "bound", self.curve_entry.curve.bind(self.placement.clock))

    @property
    def clock(self: Self) -> PlacedClock:
        """Return the clock anchored in project time."""
        return self.placement.clock

    def at(self: Self, time_ms: Exact, *, side: Side | None = None) -> T:
        """Sample the source curve at a global millisecond position."""
        try:
            return self.bound.at(time_ms, side=side)
        except CurveArithmeticError as error:
            raise BindingArithmeticError(self.author, self.curve_entry.author, error) from error


@dataclass(frozen=True, slots=True)
class PreparedClockDocument:
    """Resolved clocks and bindings indexed by their author IDs."""

    author: ClockDocument
    curves: PreparedDocument = field(init=False)
    views: tuple[PreparedClockView, ...] = field(init=False)
    placements: tuple[PreparedPlacement, ...] = field(init=False)
    bindings: tuple[PreparedLocalBinding[Value] | PreparedPlacedBinding[Value], ...] = field(
        init=False
    )
    _view_index: Mapping[str, PreparedClockView] = field(init=False, repr=False, compare=False)
    _placement_index: Mapping[str, PreparedPlacement] = field(init=False, repr=False, compare=False)
    _binding_index: Mapping[str, PreparedLocalBinding[Value] | PreparedPlacedBinding[Value]] = (
        field(init=False, repr=False, compare=False)
    )
    format_version: int = field(default=CLOCK_PREPARED_FORMAT_VERSION, init=False)

    def __post_init__(self: Self) -> None:
        if type(self.author) is not ClockDocument:
            raise TypeError("Prepared clock document requires a ClockDocument")
        curves = self.author.curves.prepare()
        views = tuple(PreparedClockView(view) for view in self.author.views)
        view_by_id = {view.author.id: view for view in views}
        tempos = {tempo.id: tempo for tempo in self.author.tempos}
        placements = tuple(
            PreparedPlacement(
                placement,
                view_by_id[placement.view_id],
                None if placement.tempo_id is None else tempos[placement.tempo_id],
            )
            for placement in self.author.placements
        )
        placement_by_id = {placement.author.id: placement for placement in placements}
        domain_by_id = {domain.id: domain for domain in self.author.curves.domains}
        curve_by_id = {entry.author.id: entry for entry in curves.entries}
        bindings: list[PreparedLocalBinding[Value] | PreparedPlacedBinding[Value]] = []
        for binding in self.author.bindings:
            curve = curve_by_id[binding.curve_id]
            if isinstance(binding, LocalBinding):
                view = view_by_id[binding.view_id]
                bindings.append(
                    PreparedLocalBinding(
                        binding, curve, view, domain_by_id[view.author.destination_domain]
                    )
                )
            else:
                bindings.append(
                    PreparedPlacedBinding(binding, curve, placement_by_id[binding.placement_id])
                )
        object.__setattr__(self, "curves", curves)
        object.__setattr__(self, "views", views)
        object.__setattr__(self, "placements", placements)
        object.__setattr__(self, "bindings", tuple(bindings))
        object.__setattr__(self, "_view_index", MappingProxyType(view_by_id))
        object.__setattr__(self, "_placement_index", MappingProxyType(placement_by_id))
        object.__setattr__(
            self, "_binding_index", MappingProxyType({item.author.id: item for item in bindings})
        )

    def view(self: Self, view_id: str) -> PreparedClockView:
        """Look up a resolved view by its author ID."""
        return self._view_index[view_id]

    def placement(self: Self, placement_id: str) -> PreparedPlacement:
        """Look up a resolved placement by its author ID."""
        return self._placement_index[placement_id]

    def get(
        self: Self, binding_id: str
    ) -> PreparedLocalBinding[Value] | PreparedPlacedBinding[Value]:
        """Resolve a binding by ID, preserving its query domain."""
        return self._binding_index[binding_id]

    def get_local(self: Self, binding_id: str) -> PreparedLocalBinding[Value]:
        """Require a binding that takes local-clock queries."""
        binding = self.get(binding_id)
        if type(binding) is not PreparedLocalBinding:
            raise TypeError(f"Binding {path_text(binding_id)} is not local")
        return binding

    def get_placed(self: Self, binding_id: str) -> PreparedPlacedBinding[Value]:
        """Require a binding that takes global-time queries."""
        binding = self.get(binding_id)
        if type(binding) is not PreparedPlacedBinding:
            raise TypeError(f"Binding {path_text(binding_id)} is not placed")
        return binding
