"""Internal typed in-memory evaluation program, separate from the scene facade."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import ClassVar, Self

from beatwright.model.affine import Affine, Point, Space, SpaceMap, Vector
from beatwright.model.curves import Angle, Color, ColorSpace, Scalar, Vec2
from beatwright.model.curves.values import Value, number
from beatwright.model.ir.clocks import (
    Binding,
    ClockDocument,
    ClockView,
    LocalBinding,
    PlacedBinding,
    Placement,
    PreparedClockDocument,
    PreparedLocalBinding,
    TempoDefinition,
)
from beatwright.model.ir.curves import CurveDocument, CurveEntry, SourceFrame, identifier
from beatwright.model.temporal import ClockDomain, LocalInstant, Side
from beatwright.model.temporal.clock import Exact, exact

PROGRAM_SEMANTIC_PROFILE = "beatwright.signals_v1"
PROGRAM_PREPARED_FORMAT_VERSION = 1
SignalValue = Value | Point | Vector | SpaceMap


class Kind(StrEnum):
    """The set of values a signal can produce."""

    SCALAR = "scalar"
    VEC2 = "vec2"
    ANGLE = "angle"
    COLOR = "color"
    POINT = "point"
    VECTOR = "vector"
    MAP = "map"


@dataclass(frozen=True, slots=True)
class SignalType:
    """A signal kind with its required coordinate or color space."""

    kind: Kind
    source: str | None = None
    destination: str | None = None
    color_space: ColorSpace | None = None

    def __post_init__(self: Self) -> None:
        if type(self.kind) is not Kind:
            raise TypeError("Signal type requires Kind")
        for space in (self.source, self.destination):
            if space is not None:
                identifier(space)
        if (self.source is not None) != (self.kind in (Kind.POINT, Kind.VECTOR, Kind.MAP)):
            raise ValueError("Only spatial types require a source space")
        if (self.destination is not None) != (self.kind is Kind.MAP):
            raise ValueError("Only map types require a destination space")
        if (self.color_space is not None) != (self.kind is Kind.COLOR):
            raise ValueError("Only color types require a color space")
        if self.color_space is not None and type(self.color_space) is not ColorSpace:
            raise TypeError("Signal color space must be ColorSpace")


SCALAR = SignalType(Kind.SCALAR)
VEC2 = SignalType(Kind.VEC2)
ANGLE = SignalType(Kind.ANGLE)


def value_type(value: SignalValue) -> SignalType:
    """Find the signal type declared by a tagged constant value."""
    if type(value) is Scalar:
        return SCALAR
    if type(value) is Vec2:
        return VEC2
    if type(value) is Angle:
        return ANGLE
    if type(value) is Color:
        return SignalType(Kind.COLOR, color_space=value.space)
    if type(value) is Point:
        return SignalType(Kind.POINT, source=value.space.id)
    if type(value) is Vector:
        return SignalType(Kind.VECTOR, source=value.space.id)
    if type(value) is SpaceMap:
        return SignalType(Kind.MAP, source=value.source.id, destination=value.destination.id)
    raise TypeError("Signal constants require a supported explicit value tag")


@dataclass(frozen=True, slots=True)
class QueryDomain:
    """None selects global exact milliseconds. Text names a local clock domain."""

    local_domain: str | None = None

    def __post_init__(self: Self) -> None:
        if self.local_domain is not None:
            identifier(self.local_domain)


GLOBAL = QueryDomain()


@dataclass(frozen=True, slots=True)
class Ref:
    """Refer to a signal by its author ID."""

    id: str

    def __post_init__(self: Self) -> None:
        identifier(self.id)

    def __bool__(self: Self) -> bool:
        raise TypeError("A signal reference has no Python truth value")


@dataclass(frozen=True, slots=True)
class Constant:
    """Produce the same tagged value for every query."""

    value: SignalValue
    version: ClassVar[str] = "constant_v1"

    def __post_init__(self: Self) -> None:
        value_type(self.value)


@dataclass(frozen=True, slots=True)
class BindingRead:
    """Sample a bound curve using its declared query domain."""

    binding_id: str
    version: ClassVar[str] = "binding_read_v1"

    def __post_init__(self: Self) -> None:
        identifier(self.binding_id)


class Arithmetic(StrEnum):
    """Supported binary operations on scalar signals."""

    ADD = "add"
    SUBTRACT = "subtract"
    MULTIPLY = "multiply"
    DIVIDE = "divide"


@dataclass(frozen=True, slots=True)
class ScalarMath:
    """Apply a binary arithmetic operator to two scalar signals."""

    operator: Arithmetic
    left: Ref
    right: Ref
    version: ClassVar[str] = "scalar_math_v1"

    def __post_init__(self: Self) -> None:
        if type(self.operator) is not Arithmetic:
            raise TypeError("Scalar math requires Arithmetic")


@dataclass(frozen=True, slots=True)
class ColorMultiply:
    """Multiply colors componentwise in their shared color space."""

    left: Ref
    right: Ref
    version: ClassVar[str] = "color_multiply_v1"


@dataclass(frozen=True, slots=True)
class PackVec2:
    """Combine scalar x and y signals into one vector value."""

    x: Ref
    y: Ref
    version: ClassVar[str] = "pack_vec2_v1"


@dataclass(frozen=True, slots=True)
class Radians:
    """Interpret a scalar signal as an angle in radians."""

    value: Ref
    version: ClassVar[str] = "radians_v1"


@dataclass(frozen=True, slots=True)
class Spatial:
    """Interpret a vector value as a point or displacement in a named space."""

    value: Ref
    space: str
    kind: Kind
    version: ClassVar[str] = "spatial_v1"

    def __post_init__(self: Self) -> None:
        identifier(self.space)
        if type(self.kind) is not Kind or self.kind not in (Kind.POINT, Kind.VECTOR):
            raise TypeError("Spatial construction requires Kind.POINT or Kind.VECTOR")


@dataclass(frozen=True, slots=True)
class Components:
    """Build a map from position, pivot, rotation, shear, and scale."""

    source: str
    destination: str
    position: Ref
    pivot: Ref
    angle: Ref
    shear: Ref
    scale: Ref
    version: ClassVar[str] = "affine_components_v1"

    def __post_init__(self: Self) -> None:
        identifier(self.source)
        identifier(self.destination)


@dataclass(frozen=True, slots=True)
class Coefficients:
    """Build a map from six affine coefficients in declared spaces."""

    source: str
    destination: str
    a: Ref
    b: Ref
    c: Ref
    d: Ref
    tx: Ref
    ty: Ref
    version: ClassVar[str] = "affine_coefficients_v1"

    def __post_init__(self: Self) -> None:
        identifier(self.source)
        identifier(self.destination)


@dataclass(frozen=True, slots=True)
class Compose:
    """Apply the child map before the parent map."""

    parent: Ref
    child: Ref
    version: ClassVar[str] = "affine_compose_v1"


@dataclass(frozen=True, slots=True)
class MatrixMix:
    """Interpolate map coefficients between endpoints in matching spaces."""

    first: Ref
    second: Ref
    progress: Ref
    version: ClassVar[str] = "affine_mix_v1"


@dataclass(frozen=True, slots=True)
class Apply:
    """Transform a point or displacement into the map's destination space."""

    transform: Ref
    value: Ref
    version: ClassVar[str] = "affine_apply_v1"


@dataclass(frozen=True, slots=True)
class Inverse:
    """Invert a map subject to a reciprocal condition bound."""

    transform: Ref
    minimum_rcond: float = 1e-12
    version: ClassVar[str] = "affine_inverse_v1"

    def __post_init__(self: Self) -> None:
        value = number(self.minimum_rcond, "Minimum reciprocal condition")
        if not 0 <= value < 1:
            raise ValueError("Minimum reciprocal condition must be in [0,1)")
        object.__setattr__(self, "minimum_rcond", value)


Operation = (
    Constant
    | BindingRead
    | ScalarMath
    | ColorMultiply
    | PackVec2
    | Radians
    | Spatial
    | Components
    | Coefficients
    | Compose
    | MatrixMix
    | Apply
    | Inverse
)
_OPERANDS: Mapping[type, tuple[str, ...]] = MappingProxyType(
    {
        Constant: (),
        BindingRead: (),
        ScalarMath: ("left", "right"),
        ColorMultiply: ("left", "right"),
        PackVec2: ("x", "y"),
        Radians: ("value",),
        Spatial: ("value",),
        Components: ("position", "pivot", "angle", "shear", "scale"),
        Coefficients: ("a", "b", "c", "d", "tx", "ty"),
        Compose: ("parent", "child"),
        MatrixMix: ("first", "second", "progress"),
        Apply: ("transform", "value"),
        Inverse: ("transform",),
    }
)


@dataclass(frozen=True, slots=True)
class Signal:
    """A versioned operation with an author ID and optional type declarations."""

    id: str
    operation: Operation
    context: tuple[SourceFrame, ...] = ()
    declared_type: SignalType | None = None
    declared_query: QueryDomain | None = None

    def __bool__(self: Self) -> bool:
        raise TypeError("An authored signal has no Python truth value")

    def __post_init__(self: Self) -> None:
        identifier(self.id)
        if type(self.operation) not in _OPERANDS:
            raise TypeError("Signal requires a supported versioned operation")
        for address in _OPERANDS[type(self.operation)]:
            if type(getattr(self.operation, address)) is not Ref:
                raise TypeError(f"Signal operand {address} requires Ref")
        context = tuple(self.context)
        if any(type(item) is not SourceFrame for item in context):
            raise TypeError("Signal context requires SourceFrame values")
        object.__setattr__(self, "context", context)
        if self.declared_type is not None and type(self.declared_type) is not SignalType:
            raise TypeError("Declared signal type requires SignalType")
        if self.declared_query is not None and type(self.declared_query) is not QueryDomain:
            raise TypeError("Declared query requires QueryDomain")


class SignalError(ValueError):
    """A rejected signal or operand, with the dependency chain when available."""

    def __init__(
        self: Self,
        signal: Signal,
        detail: str,
        *,
        operand: str | None = None,
        chain: tuple[str, ...] = (),
    ) -> None:
        self.signal_id = signal.id
        self.operation = signal.operation.version
        self.context = signal.context
        self.operand = operand
        self.chain = chain
        super().__init__(f"Signal {signal.id!r} ({self.operation}): {detail}")


class SignalEvaluationError(ArithmeticError):
    """Arithmetic failed while evaluating a specific signal operation."""

    def __init__(self: Self, signal: Signal, cause: Exception) -> None:
        self.signal_id = signal.id
        self.operation = signal.operation.version
        self.context = signal.context
        self.operands = MappingProxyType(
            {
                address: getattr(signal.operation, address)
                for address in _OPERANDS[type(signal.operation)]
            }
        )
        self.cause = cause
        super().__init__(f"Signal {signal.id!r} ({self.operation}): {cause}")


@dataclass(frozen=True, slots=True)
class EvaluationProgram:
    """Use one authoritative table set and import old envelopes explicitly."""

    id: str
    domains: tuple[ClockDomain, ...] = ()
    curves: tuple[CurveEntry[Value], ...] = ()
    views: tuple[ClockView, ...] = ()
    tempos: tuple[TempoDefinition, ...] = ()
    placements: tuple[Placement, ...] = ()
    bindings: tuple[Binding, ...] = ()
    spaces: tuple[Space, ...] = ()
    signals: tuple[Signal, ...] = ()
    outputs: tuple[Ref, ...] = ()

    def __post_init__(self: Self) -> None:
        identifier(self.id)
        for name, kinds in (
            ("domains", (ClockDomain,)),
            ("curves", (CurveEntry,)),
            ("views", (ClockView,)),
            ("tempos", (TempoDefinition,)),
            ("placements", (Placement,)),
            ("bindings", (LocalBinding, PlacedBinding)),
            ("spaces", (Space,)),
            ("signals", (Signal,)),
            ("outputs", (Ref,)),
        ):
            values = tuple(getattr(self, name))
            if any(type(item) not in kinds for item in values):
                raise TypeError(f"Program {name} has an invalid record type")
            if len({item.id for item in values}) != len(values):
                raise ValueError(f"Duplicate program {name} identity")
            object.__setattr__(self, name, values)
        self._clock_author()
        signal_ids = {signal.id for signal in self.signals}
        if any(output.id not in signal_ids for output in self.outputs):
            raise ValueError("Program output references an unknown signal")

    def _clock_author(self: Self) -> ClockDocument:
        return ClockDocument(
            self.id,
            CurveDocument(self.id, self.domains, self.curves),
            self.views,
            self.tempos,
            self.placements,
            self.bindings,
        )

    @classmethod
    def from_clocks(
        cls: type[Self],
        author: ClockDocument,
        *,
        spaces: tuple[Space, ...] = (),
        signals: tuple[Signal, ...] = (),
        outputs: tuple[Ref, ...] = (),
    ) -> EvaluationProgram:
        """Build a signal program using an existing clock document's declarations."""
        if type(author) is not ClockDocument:
            raise TypeError("Program import requires ClockDocument")
        return cls(
            author.id,
            author.curves.domains,
            author.curves.curves,
            author.views,
            author.tempos,
            author.placements,
            author.bindings,
            spaces,
            signals,
            outputs,
        )

    def prepare(self: Self) -> PreparedProgram:
        """Resolve clocks and check signal dependencies, types, and query domains."""
        return PreparedProgram(self)


def _sort(signals: tuple[Signal, ...]) -> tuple[Signal, ...]:
    """Iterative DFS retains cycle chains without Python recursion limits."""
    by_id = {signal.id: signal for signal in signals}
    complete: set[str] = set()
    result: list[Signal] = []
    for root in signals:
        if root.id in complete:
            continue
        stack: list[tuple[Signal, int]] = [(root, 0)]
        path = [root.id]
        active = {root.id}
        while stack:
            node, index = stack[-1]
            addresses = _OPERANDS[type(node.operation)]
            if index == len(addresses):
                result.append(node)
                complete.add(node.id)
                active.remove(node.id)
                path.pop()
                stack.pop()
                continue
            address = addresses[index]
            stack[-1] = node, index + 1
            ref = getattr(node.operation, address)
            dependency = by_id.get(ref.id)
            if dependency is None:
                raise SignalError(node, f"Unknown dependency {ref.id!r}", operand=address)
            if ref.id in active:
                raise SignalError(
                    node,
                    "Cyclic dependency",
                    operand=address,
                    chain=(*path[path.index(ref.id) :], ref.id),
                )
            if ref.id not in complete:
                active.add(ref.id)
                path.append(ref.id)
                stack.append((dependency, 0))
    return tuple(result)


def _infer(
    node: Signal,
    types: Mapping[str, SignalType],
    clocks: PreparedClockDocument,
    spaces: Mapping[str, Space],
) -> tuple[SignalType, QueryDomain | None]:
    op = node.operation

    def need(address: str, expected: SignalType | Kind) -> SignalType:
        actual = types[getattr(op, address).id]
        valid = actual == expected if isinstance(expected, SignalType) else actual.kind is expected
        if not valid:
            raise SignalError(node, f"Expected {expected}, received {actual}", operand=address)
        return actual

    def space(space_id: str) -> str:
        if space_id not in spaces:
            raise SignalError(node, f"Undeclared space {space_id!r}")
        return space_id

    if isinstance(op, Constant):
        result = value_type(op.value)
        for space_id in (result.source, result.destination):
            if space_id is not None:
                space(space_id)
        return result, None
    if isinstance(op, BindingRead):
        try:
            bound = clocks.get(op.binding_id)
        except KeyError as cause:
            raise SignalError(node, f"Unknown binding {op.binding_id!r}") from cause
        query = (
            QueryDomain(bound.destination.id) if isinstance(bound.author, LocalBinding) else GLOBAL
        )
        return value_type(bound.curve_entry.author.definition.default), query
    if isinstance(op, ScalarMath):
        need("left", SCALAR)
        need("right", SCALAR)
        return SCALAR, None
    if isinstance(op, ColorMultiply):
        left = need("left", Kind.COLOR)
        need("right", left)
        return left, None
    if isinstance(op, PackVec2):
        need("x", SCALAR)
        need("y", SCALAR)
        return VEC2, None
    if isinstance(op, Radians):
        need("value", SCALAR)
        return ANGLE, None
    if isinstance(op, Spatial):
        need("value", VEC2)
        return SignalType(op.kind, source=space(op.space)), None
    if isinstance(op, Components):
        for address in ("position", "pivot", "shear", "scale"):
            need(address, VEC2)
        need("angle", ANGLE)
        return SignalType(Kind.MAP, space(op.source), space(op.destination)), None
    if isinstance(op, Coefficients):
        for address in _OPERANDS[Coefficients]:
            need(address, SCALAR)
        return SignalType(Kind.MAP, space(op.source), space(op.destination)), None
    if isinstance(op, Compose):
        parent, child = need("parent", Kind.MAP), need("child", Kind.MAP)
        if child.destination != parent.source:
            raise SignalError(node, "Child destination differs from parent source", operand="child")
        return SignalType(Kind.MAP, child.source, parent.destination), None
    if isinstance(op, MatrixMix):
        first = need("first", Kind.MAP)
        need("second", first)
        need("progress", SCALAR)
        return first, None
    if isinstance(op, Apply):
        transform = need("transform", Kind.MAP)
        value = types[op.value.id]
        if value.kind not in (Kind.POINT, Kind.VECTOR) or value.source != transform.source:
            raise SignalError(
                node, "Application requires a point/vector in the map source space", operand="value"
            )
        return SignalType(value.kind, source=transform.destination), None
    if isinstance(op, Inverse):
        transform = need("transform", Kind.MAP)
        return SignalType(Kind.MAP, transform.destination, transform.source), None
    raise SignalError(node, "Unsupported operation")


def _expect[T: SignalValue](value: SignalValue, kind: type[T]) -> T:
    if not isinstance(value, kind):
        raise TypeError(f"Prepared operand must be {kind.__name__}")
    return value


def _evaluate(
    op: Operation,
    args: tuple[SignalValue, ...],
    clocks: PreparedClockDocument,
    spaces: Mapping[str, Space],
    time: Exact | LocalInstant,
    side: Side | None,
) -> SignalValue:
    # Preparation establishes operand tags. Runtime dispatch uses them without coercion.
    if isinstance(op, Constant):
        return op.value
    if isinstance(op, BindingRead):
        binding = clocks.get(op.binding_id)
        if isinstance(binding, PreparedLocalBinding):
            if not isinstance(time, LocalInstant):
                raise TypeError("Local binding requires LocalInstant")
            return binding.at(time, side=side)
        if isinstance(time, LocalInstant):
            raise TypeError("Placed binding requires exact global milliseconds")
        return binding.at(time, side=side)
    if isinstance(op, ScalarMath):
        a, b = _expect(args[0], Scalar).value, _expect(args[1], Scalar).value
        if op.operator is Arithmetic.ADD:
            value = a + b
        elif op.operator is Arithmetic.SUBTRACT:
            value = a - b
        elif op.operator is Arithmetic.MULTIPLY:
            value = a * b
        else:
            value = a / b
        if not math.isfinite(value):
            raise ArithmeticError("Scalar operation produced a nonfinite f64")
        return Scalar(value)
    if isinstance(op, ColorMultiply):
        left, right = _expect(args[0], Color), _expect(args[1], Color)
        return Color(
            left.r * right.r,
            left.g * right.g,
            left.b * right.b,
            left.a * right.a,
            left.space,
        )
    if isinstance(op, PackVec2):
        return Vec2(_expect(args[0], Scalar).value, _expect(args[1], Scalar).value)
    if isinstance(op, Radians):
        return Angle(_expect(args[0], Scalar).value)
    if isinstance(op, Spatial):
        pair = _expect(args[0], Vec2)
        kind = Point if op.kind is Kind.POINT else Vector
        return kind(pair.x, pair.y, spaces[op.space])
    if isinstance(op, Components):
        position, pivot = _expect(args[0], Vec2), _expect(args[1], Vec2)
        angle = _expect(args[2], Angle)
        shear, scale = _expect(args[3], Vec2), _expect(args[4], Vec2)
        return SpaceMap(
            Affine.components(
                position=(position.x, position.y),
                pivot=(pivot.x, pivot.y),
                angle_radians=angle.radians,
                shear=(shear.x, shear.y),
                scale=(scale.x, scale.y),
            ),
            spaces[op.source],
            spaces[op.destination],
        )
    if isinstance(op, Coefficients):
        return SpaceMap(
            Affine(*(_expect(arg, Scalar).value for arg in args)),
            spaces[op.source],
            spaces[op.destination],
        )
    if isinstance(op, Compose):
        return _expect(args[0], SpaceMap).compose(_expect(args[1], SpaceMap))
    if isinstance(op, MatrixMix):
        first, second = _expect(args[0], SpaceMap), _expect(args[1], SpaceMap)
        progress = _expect(args[2], Scalar)
        return SpaceMap(
            first.matrix.mix(second.matrix, progress.value), first.source, first.destination
        )
    if isinstance(op, Apply):
        transform, spatial = _expect(args[0], SpaceMap), args[1]
        if isinstance(spatial, Point):
            return transform.apply_point(spatial)
        return transform.apply_vector(_expect(spatial, Vector))
    if isinstance(op, Inverse):
        return _expect(args[0], SpaceMap).inverse(minimum_rcond=op.minimum_rcond)
    raise TypeError("Unknown prepared operation")


@dataclass(frozen=True, slots=True)
class PreparedProgram:
    """Ordered instructions with resolved operand slots and checked query domains."""

    author: EvaluationProgram
    clocks: PreparedClockDocument = field(init=False)
    order: tuple[Signal, ...] = field(init=False)
    types: Mapping[str, SignalType] = field(init=False)
    queries: Mapping[str, QueryDomain | None] = field(init=False)
    _spaces: Mapping[str, Space] = field(init=False, repr=False)
    _slots: Mapping[str, int] = field(init=False, repr=False)
    _operands: tuple[tuple[int, ...], ...] = field(init=False, repr=False)
    format_version: int = field(default=PROGRAM_PREPARED_FORMAT_VERSION, init=False)

    def __post_init__(self: Self) -> None:
        if type(self.author) is not EvaluationProgram:
            raise TypeError("Prepared program requires EvaluationProgram")
        clocks = self.author._clock_author().prepare()
        order = _sort(self.author.signals)
        types: dict[str, SignalType] = {}
        queries: dict[str, QueryDomain | None] = {}
        spaces = {space.id: space for space in self.author.spaces}
        domains = {domain.id for domain in self.author.domains}
        slots = {node.id: index for index, node in enumerate(order)}
        operands: list[tuple[int, ...]] = []
        for node in order:
            result, query = _infer(node, types, clocks, spaces)
            for address in _OPERANDS[type(node.operation)]:
                dependency_query = queries[getattr(node.operation, address).id]
                if dependency_query is not None:
                    if query is not None and query != dependency_query:
                        raise SignalError(node, "Incompatible query domains", operand=address)
                    query = dependency_query
            if node.declared_type is not None and node.declared_type != result:
                raise SignalError(node, "Declared result type differs from inferred type")
            if node.declared_query is not None:
                declared = node.declared_query
                if declared.local_domain is not None and declared.local_domain not in domains:
                    raise SignalError(node, "Declared query domain is undeclared")
                if query is not None and declared != query:
                    raise SignalError(node, "Declared query differs from inferred query")
                query = declared
            types[node.id], queries[node.id] = result, query
            operands.append(
                tuple(
                    slots[getattr(node.operation, address).id]
                    for address in _OPERANDS[type(node.operation)]
                )
            )
        for name, value in (
            ("clocks", clocks),
            ("order", order),
            ("types", MappingProxyType(types)),
            ("queries", MappingProxyType(queries)),
            ("_spaces", MappingProxyType(spaces)),
            ("_slots", MappingProxyType(slots)),
            ("_operands", tuple(operands)),
        ):
            object.__setattr__(self, name, value)

    def at(
        self: Self,
        time: Exact | LocalInstant,
        *,
        outputs: tuple[Ref, ...] | None = None,
        side: Side | None = None,
    ) -> Mapping[str, SignalValue]:
        """Evaluate the requested outputs and their dependencies for one exact query."""
        if side is not None and type(side) is not Side:
            raise TypeError("Query side requires Side or None")
        selected = self.author.outputs if outputs is None else tuple(outputs)
        if any(type(output) is not Ref for output in selected):
            raise TypeError("Program outputs require Ref values")
        if len({output.id for output in selected}) != len(selected):
            raise ValueError("Repeated output reference")
        query = QueryDomain(time.domain.id) if isinstance(time, LocalInstant) else GLOBAL
        if isinstance(time, LocalInstant):
            if time.domain not in self.author.domains:
                raise TypeError("Query uses an undeclared or contradictory clock domain")
        else:
            time = exact(time, "Program global time")
        needed: set[int] = set()
        pending = []
        for output in selected:
            if output.id not in self.queries:
                raise ValueError(f"Unknown output signal {output.id!r}")
            expected = self.queries[output.id]
            if expected is not None and expected != query:
                raise TypeError(f"Signal {output.id!r} requires query {expected}")
            pending.append(self._slots[output.id])
        while pending:
            slot = pending.pop()
            if slot not in needed:
                needed.add(slot)
                pending.extend(self._operands[slot])
        values: dict[int, SignalValue] = {}
        for slot, node in enumerate(self.order):
            if slot not in needed:
                continue
            try:
                values[slot] = _evaluate(
                    node.operation,
                    tuple(values[index] for index in self._operands[slot]),
                    self.clocks,
                    self._spaces,
                    time,
                    side,
                )
            except (ArithmeticError, ValueError, TypeError) as cause:
                raise SignalEvaluationError(node, cause) from cause
        return MappingProxyType({output.id: values[self._slots[output.id]] for output in selected})
