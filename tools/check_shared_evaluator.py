"""Generate/replay experimental native conformance cases against Python.

Run with uv and an explicitly built evaluator executable. This does not build
Rust or claim that the production renderer uses this experimental consumer.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from collections.abc import Iterable, Iterator
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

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
    RetimeOp,
    ReverseOp,
    TempoDefinition,
    TrimOp,
)
from beatwright.model.ir.curves import SourceFrame
from beatwright.model.ir.kernel_fixture import fixture_batch, lower_fixture, reference_fixture
from beatwright.model.ir.program_codec import program_loads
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
    MeterEvent,
    Side,
    TempoEvent,
    TempoMap,
    Unit,
    ms,
    pulses,
    quarters,
)

type EvaluatorCase = tuple[str, PreparedProgram, tuple[ProgramQuery, ...], tuple[Ref, ...] | None]


def dump(path: Path, value: object) -> None:
    """Write a fixture record as UTF-8 JSON."""
    path.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )


def cases() -> Iterator[EvaluatorCase]:
    """Assemble the author programs and queries used in the cross-runtime comparison."""
    old = Path(__file__).resolve().parents[1] / "tests/fixtures/evaluator/program.json"
    payload = old.read_bytes()
    assert (
        hashlib.sha256(payload).hexdigest()
        == "5326ccc89ef334532217abcab9cd054b6f3a66265a5738a7a60f7d5da6e63647"
    )
    base = program_loads(payload)
    context = (SourceFrame("海の章", SourceSpan("scenes/海.py", 17, 3)),)
    base = replace(
        base,
        signals=tuple(replace(node, context=context) for node in base.signals),
        bindings=tuple(replace(row, context=context) for row in base.bindings),
        placements=tuple(replace(row, context=context) for row in base.placements),
    )
    anchor = Fraction(2**80, 3)
    q = tuple(
        ProgramQuery(anchor + t, side)
        for t in (0, Fraction(4, 3), Fraction(8, 3))
        for side in (None, Side.LEFT, Side.RIGHT)
    )
    unknown = ProgramQuery(ClockDomain("unknown", Unit.MILLISECONDS).at(0))
    local = ProgramQuery(base.domains[0].at(0))
    outside = ProgramQuery(anchor - 1)
    yield "exact", base.prepare(), (outside, *q, unknown, q[3], q[0], q[8], outside), None
    yield (
        "typed-intermediates",
        base.prepare(),
        q,
        tuple(Ref(name) for name in ("out", "point", "xy", "zero", "map")),
    )
    yield (
        "local-constants",
        base.prepare(),
        (unknown, local, ProgramQuery(0), outside),
        (Ref("map"), Ref("zero")),
    )
    yield "empty-selection", base.prepare(), (unknown, local, outside, *q), ()
    constants = replace(
        base,
        signals=(
            Signal("negative-zero", Constant(Scalar(-0.0)), context),
            Signal("point-constant", Constant(Point(-0.0, 7, Space("shape"))), context),
            Signal("global-only", Constant(Scalar(1)), context, declared_query=QueryDomain()),
        ),
        outputs=(Ref("negative-zero"), Ref("point-constant")),
    )
    yield "signed-zero", constants.prepare(), (local, ProgramQuery(0), unknown), None
    yield (
        "declared-global",
        constants.prepare(),
        (local, ProgramQuery(0), unknown),
        (Ref("global-only"),),
    )
    unsorted = replace(
        base.curves[0],
        definition=Curve(
            base.domains[0], Scalar(-0.0), tuple(reversed(base.curves[0].definition.segments))
        ),
    )
    yield "unsorted-author-steps", replace(base, curves=(unsorted,)).prepare(), q, None
    empty_curve = replace(base.curves[0], definition=Curve(base.domains[0], Scalar(-0.0)))
    yield "default-only", replace(base, curves=(empty_curve,)).prepare(), q, (Ref("read"),)
    extra = (
        Signal("big-point", Constant(Point(1e308, 1e308, Space("shape"))), context),
        Signal(
            "big-map",
            Constant(SpaceMap(Affine(1e308, 0, -1e308, 1, 0, 0), Space("shape"), Space("canvas"))),
            context,
        ),
        Signal("other-failure", Apply(Ref("big-map"), Ref("big-point")), context),
        Signal("shared-root", Apply(Ref("map"), Ref("point")), context),
    )
    two = replace(base, signals=(*base.signals, *extra)).prepare()
    yield (
        "topological-errors",
        two,
        (outside, q[0], unknown, outside),
        (Ref("other-failure"), Ref("map"), Ref("shared-root"), Ref("out")),
    )
    yield (
        "finite-partial-refusal",
        two,
        (q[0], outside, q[3]),
        (Ref("map"), Ref("out"), Ref("other-failure")),
    )
    view = base.views[0]
    history = replace(
        view,
        operations=(
            TrimOp(Duration(Fraction(1, 3), Unit.MILLISECONDS), Duration(2, Unit.MILLISECONDS)),
            ReverseOp(),
            RetimeOp(Fraction(5, 2)),
        ),
    )
    modified = replace(base, views=(history,)).prepare()
    duration = modified.clocks.placements[0].clock.clip.duration.value
    mq = tuple(
        ProgramQuery(anchor + t, side)
        for t in (0, duration / 2, duration)
        for side in (None, Side.LEFT, Side.RIGHT)
    )
    yield "composed-clock", modified, (outside, *mq, q[8]), None

    # Exact boundaries, gaps and discontinuities across every easing and clock view.
    domain = base.domains[0]
    for ease in Ease:
        segments = (
            Step(domain.at(2), Scalar(90)),
            Tween(
                domain.at(Fraction(1, 3)),
                domain.at(Fraction(4, 3)),
                Scalar(-2),
                Scalar(8),
                ease,
                SourceSpan("scenes/波.py", 27, 2),
            ),
            Tween(domain.at(Fraction(4, 3)), domain.at(2), Scalar(50), Scalar(60), ease),
            Tween(
                domain.at(Fraction(7, 3)),
                domain.at(Fraction(8, 3)),
                Scalar(-0.0),
                Scalar(0.0),
                ease,
            ),
        )
        entry = replace(base.curves[0], definition=Curve(domain, Scalar(-0.0), segments))
        for label, operations in (
            ("forward", ()),
            ("reverse", (ReverseOp(),)),
            (
                "trim-retime",
                (
                    TrimOp(
                        Duration(Fraction(1, 2), Unit.MILLISECONDS),
                        Duration(Fraction(5, 2), Unit.MILLISECONDS),
                    ),
                    ReverseOp(),
                    RetimeOp(Fraction(5, 2)),
                ),
            ),
        ):
            author = replace(base, curves=(entry,), views=(replace(view, operations=operations),))
            program = author.prepare()
            clock = program.clocks.placements[0].clock
            clip = clock.clip
            source_times = (
                0,
                Fraction(1, 3),
                Fraction(1, 2),
                1,
                Fraction(4, 3),
                Fraction(5, 3),
                2,
                Fraction(13, 6),
                Fraction(7, 3),
                Fraction(8, 3),
            )
            offsets = {Fraction(0), clip.duration.value}
            offsets.update(
                (t - clip.source_start) / clip.source_rate
                for t in source_times
                if 0 <= (t - clip.source_start) / clip.source_rate <= clip.duration.value
            )
            queries = tuple(
                ProgramQuery(clock.start_ms + t, side)
                for t in sorted(offsets, reverse=True)
                for side in (None, Side.LEFT, Side.RIGHT)
            )
            yield f"tween-{ease.value}-{label}", program, (*queries, queries[0]), (Ref("read"),)
        # A well-formed interior exact progress can be too small for f64.
        for label, a, b, progress in (
            ("underflow", 0.0, 1.0, Fraction(1, 2**1200)),
            ("finite-extremes", -1.7976931348623157e308, 1.7976931348623157e308, Fraction(1, 3)),
            ("subnormal", -5e-324, 5e-324, Fraction(1, 3)),
        ):
            definition = Curve(
                domain,
                Scalar(-0.0),
                (
                    Tween(
                        domain.at(0),
                        domain.at(1),
                        Scalar(a),
                        Scalar(b),
                        ease,
                        SourceSpan("scenes/波.py", 31),
                    ),
                ),
            )
            author = replace(
                base,
                curves=(replace(entry, definition=definition),),
                views=(replace(view, operations=()),),
            )
            yield (
                f"tween-{ease.value}-{label}",
                author.prepare(),
                (
                    ProgramQuery(anchor + progress),
                    ProgramQuery(anchor),
                    ProgramQuery(anchor + 1),
                    ProgramQuery(anchor + progress),
                ),
                (Ref("read"),),
            )

    # Use the same clocks, prepared curve index and reference for typed values.
    # Unequal channels expose component order and implicit conversions.
    typed_values = (
        ("vec2", Vec2(-0.0, -2), Vec2(8, 0.0), Vec2(91, -7)),
        ("angle", Angle(-7), Angle(19), Angle(91)),
        (
            "linear-color",
            Color(0, 0.25, 1, -0.0, ColorSpace.LINEAR_SRGB),
            Color(1, 0.75, 0, 1, ColorSpace.LINEAR_SRGB),
            Color(0.1, 0.3, 0.9, 0.7, ColorSpace.LINEAR_SRGB),
        ),
        (
            "encoded-color",
            Color(0, 0.25, 1, -0.0, ColorSpace.ENCODED_SRGB),
            Color(1, 0.75, 0, 1, ColorSpace.ENCODED_SRGB),
            Color(0.1, 0.3, 0.9, 0.7, ColorSpace.ENCODED_SRGB),
        ),
    )
    for label, first, last, held in typed_values:
        for ease in Ease:
            definition = Curve(
                domain,
                held,
                (
                    Step(domain.at(2), held),
                    Tween(
                        domain.at(Fraction(1, 3)),
                        domain.at(Fraction(4, 3)),
                        first,
                        last,
                        ease,
                        SourceSpan("scenes/色と回転.py", 51, 4),
                    ),
                    Tween(domain.at(Fraction(7, 3)), domain.at(Fraction(8, 3)), last, first, ease),
                ),
            )
            typed_base = replace(
                base,
                curves=(replace(base.curves[0], definition=definition),),
                signals=(
                    Signal("read", BindingRead(base.bindings[0].id), context),
                    Signal("typed-constant", Constant(first), context),
                ),
                outputs=(Ref("read"), Ref("typed-constant")),
            )
            for clock_label, operations in (
                ("forward", ()),
                ("reverse", (ReverseOp(),)),
                (
                    "trim-retime",
                    (
                        TrimOp(
                            Duration(Fraction(1, 2), Unit.MILLISECONDS),
                            Duration(Fraction(5, 2), Unit.MILLISECONDS),
                        ),
                        ReverseOp(),
                        RetimeOp(Fraction(5, 2)),
                    ),
                ),
            ):
                program = replace(
                    typed_base, views=(replace(view, operations=operations),)
                ).prepare()
                clock = program.clocks.placements[0].clock
                clip = clock.clip
                offsets = {Fraction(0), clip.duration.value}
                for t in (
                    0,
                    Fraction(1, 3),
                    Fraction(1, 2),
                    1,
                    Fraction(4, 3),
                    Fraction(5, 3),
                    2,
                    Fraction(13, 6),
                    Fraction(7, 3),
                    Fraction(8, 3),
                ):
                    offset = (t - clip.source_start) / clip.source_rate
                    if 0 <= offset <= clip.duration.value:
                        offsets.add(offset)
                queries = tuple(
                    ProgramQuery(clock.start_ms + t, side)
                    for t in sorted(offsets, reverse=True)
                    for side in (None, Side.LEFT, Side.RIGHT)
                )
                yield (
                    f"typed-{label}-{ease.value}-{clock_label}",
                    program,
                    (
                        *queries,
                        queries[0],
                        ProgramQuery(clock.start_ms - 1),
                        queries[-1],
                    ),
                    None,
                )

    # Equal values preserve the first value, including signed zeros.
    # For unequal values, interpolate zero components as usual.
    special_values = (
        ("vec-equal-zero", Vec2(-0.0, 0.0), Vec2(0.0, -0.0)),
        ("vec-unequal-zero", Vec2(-0.0, 1), Vec2(0.0, 2)),
        (
            "vec-extremes",
            Vec2(-1.7976931348623157e308, 1.7976931348623157e308),
            Vec2(1.7976931348623157e308, -1.7976931348623157e308),
        ),
        ("vec-subnormal", Vec2(-5e-324, 5e-324), Vec2(5e-324, -5e-324)),
        ("angle-extremes", Angle(-1.7976931348623157e308), Angle(1.7976931348623157e308)),
        ("angle-zero", Angle(-0.0), Angle(0.0)),
        (
            "color-equal-zero",
            Color(-0.0, 0, 0.25, 1, ColorSpace.LINEAR_SRGB),
            Color(0.0, -0.0, 0.25, 1, ColorSpace.LINEAR_SRGB),
        ),
        (
            "color-unequal-zero",
            Color(-0.0, 0, 0.25, 1, ColorSpace.ENCODED_SRGB),
            Color(0.0, -0.0, 0.75, 1, ColorSpace.ENCODED_SRGB),
        ),
    )
    for label, first, last in special_values:
        for ease in Ease:
            definition = Curve(
                domain,
                first,
                (
                    Tween(
                        domain.at(0),
                        domain.at(1),
                        first,
                        last,
                        ease,
                        SourceSpan("scenes/色と回転.py", 73),
                    ),
                ),
            )
            author = replace(
                base,
                curves=(replace(base.curves[0], definition=definition),),
                views=(replace(view, operations=()),),
                signals=(Signal("read", BindingRead(base.bindings[0].id), context),),
                outputs=(Ref("read"),),
            )
            queries = tuple(
                ProgramQuery(anchor + t)
                for t in (
                    Fraction(1, 2**1200),
                    0,
                    Fraction(1, 3),
                    Fraction(1, 2),
                    Fraction(2, 3),
                    1,
                    Fraction(1, 2**1200),
                )
            )
            yield f"typed-{label}-{ease.value}", author.prepare(), queries, None

    yield from signal_cases(base, context)


def signal_cases(
    base: EvaluationProgram, context: tuple[SourceFrame, ...]
) -> Iterator[EvaluatorCase]:
    """Exact non-trigonometric reference cases for the coherent signal family."""
    shape, canvas = base.spaces
    local = ProgramQuery(base.domains[0].at(0))
    queries = (ProgramQuery(0), local, ProgramQuery(1), ProgramQuery(-1))

    def program(nodes: Iterable[Signal], outputs: Iterable[str] | None = None) -> PreparedProgram:
        return replace(
            base,
            signals=tuple(nodes),
            outputs=tuple(
                Ref(name)
                for name in (outputs if outputs is not None else [node.id for node in nodes])
            ),
        ).prepare()

    def constant(name: str, value: SignalValue) -> Signal:
        return Signal(name, Constant(value), context)

    maximum = float.fromhex("0x1.fffffffffffffp1023")
    for operator in Arithmetic:
        for label, a, b in (
            ("ordinary", 7.0, -3.0),
            ("zeros", -0.0, 0.0),
            ("extreme", maximum, 2.0),
            ("opposite", maximum, -maximum),
            ("subnormal", -5e-324, 2.0),
        ):
            nodes = (
                constant("left", Scalar(a)),
                constant("right", Scalar(b)),
                Signal("math", ScalarMath(operator, Ref("left"), Ref("right")), context),
            )
            yield f"signal-{operator.value}-{label}", program(nodes), queries, None
    for label, value in (("negative-zero", -0.0), ("extreme", maximum), ("tiny", 5e-324)):
        nodes = (
            constant("number", Scalar(value)),
            Signal("angle", Radians(Ref("number")), context),
        )
        yield f"signal-radians-{label}", program(nodes), queries, None

    domain = base.domains[0]
    entry = replace(
        base.curves[0],
        definition=Curve(
            domain,
            Scalar(-0.0),
            (
                Step(domain.at(0), Scalar(1)),
                Step(domain.at(Fraction(4, 3)), Scalar(0)),
                Step(domain.at(Fraction(8, 3)), Scalar(2)),
            ),
        ),
    )
    for operator in Arithmetic:
        nodes = (
            constant("left", Scalar(maximum)),
            Signal("right", BindingRead(base.bindings[0].id), context),
            Signal("math", ScalarMath(operator, Ref("left"), Ref("right")), context),
        )
        for label, operations in (("forward", ()), ("reverse", (ReverseOp(),))):
            author = replace(
                base,
                curves=(entry,),
                signals=nodes,
                outputs=(Ref("left"), Ref("math")),
                views=(replace(base.views[0], operations=operations),),
            )
            prepared = author.prepare()
            anchor = prepared.clocks.placements[0].clock.start_ms
            q = tuple(
                ProgramQuery(anchor + t, side)
                for t in (Fraction(4, 3), 0, Fraction(8, 3), Fraction(4, 3), 0)
                for side in (None, Side.LEFT, Side.RIGHT)
            )
            yield f"signal-{operator.value}-dynamic-{label}", prepared, q, None

    maps = (
        ("identity", Affine.identity()),
        ("translated", Affine(2, 0, 0, 3, 10, 20)),
        ("reflected-shear", Affine(-2, 1, 3, 4, 5, -6)),
        ("translation-overflow", Affine(maximum, 0, 0, 1, maximum, 0)),
        ("product-overflow", Affine(maximum, 0, -maximum, 1, 0, 0)),
        ("signed-zero", Affine(-0.0, 0.0, -0.0, 1, -0.0, 0.0)),
    )
    for label, matrix in maps:
        nodes = (
            constant("map", SpaceMap(matrix, shape, canvas)),
            constant("xy", Vec2(2, 2)),
            constant("vector-constant", Vector(2, -0.0, shape)),
            Signal("point", Spatial(Ref("xy"), shape.id, Kind.POINT), context),
            Signal("vector", Spatial(Ref("xy"), shape.id, Kind.VECTOR), context),
            Signal("point-out", Apply(Ref("map"), Ref("point")), context),
            Signal("vector-out", Apply(Ref("map"), Ref("vector")), context),
            Signal("constant-out", Apply(Ref("map"), Ref("vector-constant")), context),
        )
        prepared = program(nodes)
        for target in ("point-out", "vector-out", "constant-out"):
            yield f"signal-{label}-{target}", prepared, queries, (Ref(target), Ref("map"))

    # Build maps from coefficient instructions, then compose and independently mix.
    for label, first, last in (
        ("ordinary", Affine(2, 1, -1, 3, 5, 7), Affine(-1, 2, 3, -2, 11, -13)),
        (
            "extremes",
            Affine(maximum, 0, 0, maximum, -maximum, 0),
            Affine(-maximum, 0, 0, maximum, maximum, -0.0),
        ),
        ("zeros", Affine(-0.0, 0.0, -0.0, 1, -0.0, 0.0), Affine(0.0, -0.0, 0.0, 1, 0.0, -0.0)),
    ):
        for progress in (0.0, 1.0, 0.5, 0.75, -0.25, 1.25):
            nodes = [
                constant("c-" + name, Scalar(getattr(first, name)))
                for name in ("a", "b", "c", "d", "tx", "ty")
            ]
            nodes.extend(
                (
                    Signal(
                        "first",
                        Coefficients(
                            shape.id,
                            canvas.id,
                            *(Ref("c-" + name) for name in ("a", "b", "c", "d", "tx", "ty")),
                        ),
                        context,
                    ),
                    constant("last", SpaceMap(last, shape, canvas)),
                    constant("progress", Scalar(progress)),
                    Signal("mixed", MatrixMix(Ref("first"), Ref("last"), Ref("progress")), context),
                )
            )
            yield (
                f"signal-mix-{label}-{progress}",
                program(nodes),
                queries,
                (Ref("mixed"), Ref("first")),
            )
        child = SpaceMap(last, shape, shape)
        nodes = (
            constant("parent", SpaceMap(first, shape, canvas)),
            constant("child", child),
            Signal("composed", Compose(Ref("parent"), Ref("child")), context),
        )
        yield f"signal-compose-{label}", program(nodes), queries, None

    for label, matrix, threshold in (
        ("ordinary", Affine(2, 1, 3, 4, 5, 6), 1e-12),
        ("reflection", Affine(-2, 0, 0, 3, 4, 5), 0.0),
        ("zero", Affine(0, 0, 0, 0, 1, 2), 0.0),
        ("singular", Affine(1, 1, 1, 1, 1, 2), 0.0),
        ("below-condition", Affine(1, 0, 0, 1e-13, 0, 0), 1e-12),
        ("above-condition", Affine(1, 0, 0, 1e-11, 0, 0), 1e-12),
        ("tiny", Affine(5e-324, 0, 0, 5e-324, 0, 0), 0.0),
        ("huge", Affine(maximum, 0, 0, maximum, 0, 0), 0.0),
        ("translation-overflow", Affine(0.5, 0, 0, 0.5, maximum, maximum), 0.0),
    ):
        nodes = (
            constant("map", SpaceMap(matrix, shape, canvas)),
            Signal("inverse", Inverse(Ref("map"), minimum_rcond=threshold), context),
            constant("point", Point(0.25, -0.5, shape)),
            Signal("forward", Apply(Ref("map"), Ref("point")), context),
            Signal("roundtrip", Apply(Ref("inverse"), Ref("forward")), context),
        )
        prepared = program(nodes)
        yield f"signal-inverse-{label}", prepared, queries, (Ref("inverse"),)
        yield f"signal-roundtrip-{label}", prepared, queries, (Ref("roundtrip"),)

    # Zero-angle component graphs isolate ordinary matrix construction from host trig.
    for label, position, pivot, shear, scale in (
        ("ordinary", Vec2(3, 4), Vec2(1, 2), Vec2(0.25, -0.5), Vec2(2, 3)),
        ("reflection", Vec2(-0.0, 0.0), Vec2(4, -2), Vec2(0, 0), Vec2(-2, 3)),
        ("zero-scale", Vec2(2, 3), Vec2(1, 2), Vec2(0, 0), Vec2(0, 0)),
        ("shear-overflow", Vec2(0, 0), Vec2(0, 0), Vec2(maximum, maximum), Vec2(1, 1)),
        ("pivot-overflow", Vec2(maximum, 0), Vec2(maximum, 0), Vec2(0, 0), Vec2(1, 1)),
    ):
        nodes = [
            constant(name, value)
            for name, value in (
                ("position", position),
                ("pivot", pivot),
                ("angle", Angle(-0.0)),
                ("shear", shear),
                ("scale", scale),
            )
        ]
        nodes.append(
            Signal(
                "map",
                Components(
                    shape.id,
                    canvas.id,
                    *(Ref(name) for name in ("position", "pivot", "angle", "shear", "scale")),
                ),
                context,
            )
        )
        yield f"signal-components-{label}", program(nodes), queries, (Ref("map"),)

    # Requested-root order cannot supersede the authored dependency traversal.
    nodes = (
        constant("left", Scalar(maximum)),
        constant("zero", Scalar(0)),
        Signal("overflow", ScalarMath(Arithmetic.MULTIPLY, Ref("left"), Ref("left")), context),
        Signal("divide", ScalarMath(Arithmetic.DIVIDE, Ref("left"), Ref("zero")), context),
        Signal("radians", Radians(Ref("overflow")), context),
    )
    prepared = program(nodes)
    for roots in (("divide", "radians"), ("radians", "divide"), ("zero",), ()):
        yield (
            "signal-ordered-failure-" + "-".join(roots),
            prepared,
            queries,
            tuple(Ref(name) for name in roots),
        )

    # The animated scale makes both inverses fail and recover. The same
    # binding also crosses the valid range for matrix-mix progress.
    dynamic_nodes = (
        Signal("read", BindingRead(base.bindings[0].id), context),
        constant("zero", Scalar(-0.0)),
        constant("one", Scalar(1)),
        constant("origin", Vec2(0, 0)),
        Signal("angle", Radians(Ref("zero")), context),
        Signal("scale", PackVec2(Ref("read"), Ref("one")), context),
        Signal(
            "coefficients",
            Coefficients(
                shape.id,
                canvas.id,
                Ref("read"),
                Ref("zero"),
                Ref("zero"),
                Ref("one"),
                Ref("zero"),
                Ref("zero"),
            ),
            context,
        ),
        Signal(
            "components",
            Components(
                shape.id,
                canvas.id,
                Ref("origin"),
                Ref("origin"),
                Ref("angle"),
                Ref("origin"),
                Ref("scale"),
            ),
            context,
        ),
        Signal("inverse-coefficients", Inverse(Ref("coefficients")), context),
        Signal("inverse-components", Inverse(Ref("components")), context),
        Signal("mixed", MatrixMix(Ref("coefficients"), Ref("components"), Ref("read")), context),
    )
    for label, operations in (("forward", ()), ("reverse", (ReverseOp(),))):
        author = replace(
            base,
            curves=(entry,),
            signals=dynamic_nodes,
            outputs=(Ref("mixed"),),
            views=(replace(base.views[0], operations=operations),),
        )
        prepared = author.prepare()
        anchor = prepared.clocks.placements[0].clock.start_ms
        dynamic_queries = tuple(
            ProgramQuery(anchor + t, side)
            for t in (Fraction(4, 3), 0, Fraction(8, 3), Fraction(4, 3), 0)
            for side in (None, Side.LEFT, Side.RIGHT)
        )
        for target in ("inverse-coefficients", "inverse-components", "mixed"):
            yield (
                f"signal-dynamic-{target}-{label}",
                prepared,
                dynamic_queries,
                (Ref("one"), Ref(target)),
            )

    for unit in (Unit.MILLISECONDS, Unit.QUARTERS):
        source = ClockDomain("clock-source", unit)
        destination = ClockDomain("clock-destination", unit)
        other = ClockDomain("other-domain", unit)
        duration = Duration(4, unit)
        context = (SourceFrame("clock view", SourceSpan("scenes/clock.py", 41, 2)),)
        entry = replace(
            base.curves[0],
            definition=Curve(
                source,
                Scalar(-1),
                (
                    Step(source.at(0), Scalar(10)),
                    Step(source.at(1), Scalar(20), SourceSpan("scenes/clock.py", 44, 4)),
                    Step(source.at(2), Scalar(30)),
                    Step(source.at(4), Scalar(40)),
                ),
            ),
            context=context,
        )
        view = ClockView(
            "clock-view",
            source.id,
            destination.id,
            ClipClock(duration),
            (ReverseOp(), TrimOp(Duration(1, unit), Duration(4, unit)), RetimeOp(2)),
            context,
        )
        nodes = (
            Signal("local-read", BindingRead("local-binding"), context),
            Signal("placed-read", BindingRead("placed-binding"), context),
            Signal("one", Constant(Scalar(1)), context),
            Signal(
                "local-constant",
                Constant(Scalar(2)),
                context,
                declared_query=QueryDomain(destination.id),
            ),
            Signal(
                "local-chain", ScalarMath(Arithmetic.ADD, Ref("local-read"), Ref("one")), context
            ),
        )
        tempo = TempoMap(
            tempos=(TempoEvent(0, 500), TempoEvent(1000, 250), TempoEvent(2000, 400)),
            meters=(MeterEvent(0, 6, 8), MeterEvent(1500, 4, 4)),
            extrapolate_before=True,
            extrapolate_after=True,
        )
        clock_program = replace(
            base,
            domains=(source, destination, other),
            curves=(entry,),
            views=(view,),
            tempos=(TempoDefinition("tempo", tempo, context),),
            placements=(Placement("clock-placement", view.id, Instant(750), "tempo", context),),
            bindings=(
                LocalBinding("local-binding", entry.id, view.id, context),
                PlacedBinding("placed-binding", entry.id, "clock-placement", context),
            ),
            signals=nodes,
            outputs=(Ref("local-chain"),),
            spaces=(),
        ).prepare()
        local_queries = tuple(
            ProgramQuery(destination.at(t), side)
            for t in (Fraction(3, 2), 0, Fraction(1, 2), 1, 0, 2)
            for side in (None, Side.LEFT, Side.RIGHT)
        )
        wrong_queries = (
            ProgramQuery(source.at(0)),
            ProgramQuery(other.at(0)),
            ProgramQuery(0),
            ProgramQuery(ClockDomain("missing-clock", unit).at(0)),
        )
        label = unit.value
        yield (
            f"clock-local-{label}",
            clock_program,
            (*local_queries, *wrong_queries, local_queries[2]),
            None,
        )
        yield (
            f"clock-local-constant-{label}",
            clock_program,
            (*wrong_queries, *local_queries[:3]),
            (Ref("local-constant"),),
        )
        yield (
            f"clock-mixed-selection-{label}",
            clock_program,
            (*local_queries[:3], ProgramQuery(750), local_queries[0]),
            (Ref("local-read"), Ref("placed-read")),
        )
        yield (
            f"clock-empty-selection-{label}",
            clock_program,
            (*wrong_queries, *local_queries[:1]),
            (),
        )
        global_queries = tuple(
            ProgramQuery(t, side)
            for t in (1000, 750, 1250, 749, 1500, 750, 2000)
            for side in (None, Side.LEFT, Side.RIGHT)
        )
        yield f"clock-placed-{label}", clock_program, global_queries, (Ref("placed-read"),)

    # Identical offset components in different orders cross tempo/meter knots.
    for label, offsets in (
        ("quarter-first", (quarters(1), ms(100), pulses(1), quarters(-1))),
        ("millisecond-first", (ms(100), quarters(1), pulses(1), quarters(-1))),
    ):
        varied = replace(
            clock_program.author,
            placements=(
                Placement("clock-placement", "clock-view", Instant(750, offsets), "tempo", context),
            ),
        ).prepare()
        queries = tuple(
            ProgramQuery(t, side)
            for t in (1500, 1000, 1250, 1750, 750, 2000, 1500)
            for side in (None, Side.LEFT, Side.RIGHT)
        )
        yield f"clock-ordered-offsets-{label}", varied, queries, (Ref("placed-read"),)

    # These anchors round to the same binary64 value. Exact seeks fall on
    # either side of a knot.
    huge = Fraction(2**80, 3)
    huge_tempo = TempoMap(
        tempos=(TempoEvent(huge, 500), TempoEvent(huge + 1000, 250)),
        meters=(MeterEvent(huge, 7, 8),),
        extrapolate_before=True,
        extrapolate_after=True,
    )
    huge_program = replace(
        clock_program.author,
        tempos=(TempoDefinition("tempo", huge_tempo, context),),
        placements=(
            Placement("clock-placement", "clock-view", Instant(huge + 750), "tempo", context),
        ),
    ).prepare()
    huge_queries = tuple(
        ProgramQuery(huge + t, side)
        for t in (1000, 750, 1125, 749, 1000, 1250)
        for side in (None, Side.LEFT, Side.RIGHT)
    )
    yield "clock-huge-quarter-knot", huge_program, huge_queries, (Ref("placed-read"),)


def generate(work: Path) -> list[dict[str, str]]:
    """Write evaluator inputs and expected output for each fixture."""
    manifest = []
    for name, program, queries, outputs in cases():
        folder = work / name
        folder.mkdir(parents=True, exist_ok=True)
        for filename, payload in (
            ("plan.json", lower_fixture(program)),
            ("batch.json", fixture_batch(program, queries, outputs=outputs)),
            ("expected.json", reference_fixture(program, queries, outputs=outputs)),
        ):
            (folder / filename).write_text(payload, encoding="utf-8")
        manifest.append(
            {
                "case": name,
                **{
                    filename: hashlib.sha256((folder / filename).read_bytes()).hexdigest()
                    for filename in ("plan.json", "batch.json", "expected.json")
                },
            }
        )
    dump(work / "manifest.json", manifest)
    return manifest


def replay(binary: Path, work: Path, manifest: list[dict[str, str]]) -> None:
    """Run an evaluator binary against the generated fixture manifest."""
    results = []
    for row in manifest:
        folder = work / row["case"]
        command = [str(binary), str(folder / "plan.json"), str(folder / "batch.json")]
        run = subprocess.run(command, capture_output=True, timeout=30, check=False)
        (folder / "native.stdout").write_bytes(run.stdout)
        (folder / "native.stderr").write_bytes(run.stderr)
        assert run.returncode == 0, (
            row["case"],
            run.returncode,
            run.stderr.decode(errors="replace"),
        )
        actual, expected = (
            json.loads(run.stdout),
            json.loads((folder / "expected.json").read_bytes()),
        )
        assert actual == expected, row["case"]
        results.append(
            {
                "case": row["case"],
                "queries": len(actual["results"]),
                "status": "passed",
                "stdout_sha256": hashlib.sha256(run.stdout).hexdigest(),
            }
        )
    dump(
        work / "native-result.json",
        {
            "scope": "experimental exact-time fixture, not complete engine or release qualification",
            "status": "passed",
            "binary": str(binary),
            "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
            "cases": results,
        },
    )


def main() -> None:
    """Generate or replay the shared evaluator fixtures from the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--binary", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        raise SystemExit("Use a new output directory to preserve earlier receipts")
    args.output.mkdir(parents=True)
    manifest = generate(args.output)
    if args.binary is not None:
        replay(args.binary.resolve(), args.output, manifest)
    print(f"Generated {len(manifest)} exact-time conformance cases at {args.output}")


if __name__ == "__main__":
    main()
