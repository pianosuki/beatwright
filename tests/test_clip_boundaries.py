"""Independent composition probes for structural identity and exact clock ownership."""

from __future__ import annotations

import struct
from dataclasses import replace
from fractions import Fraction

import pytest

from beatwright.author import (
    Canvas,
    Clip,
    PlacedClip,
    Rect,
    Scene,
    SourceSpan,
    Transform,
    VectorInput,
    at_ms,
    curve,
    lms,
    ms,
    step,
    tween,
)
from beatwright.model.curves import Curve, Ease, Tween, Vec2
from beatwright.model.ir.signals import BindingRead, Spatial
from beatwright.model.temporal import ClockDomain, Side, Unit
from beatwright.model.temporal.clock import Instant
from beatwright.model.temporal.local import LocalInstant


def rect(
    name: str,
    window: tuple[Instant, Instant] | tuple[LocalInstant, LocalInstant],
    *,
    position: VectorInput = (10, 20),
    order: int = 0,
) -> Rect:
    return Rect(name, window, 2, 2, "#123456", Transform(position), order=order)


def scene(*items: PlacedClip | Rect) -> Scene:
    return Scene("composition", Canvas(320, 180), items)


def bits(x: float, y: float) -> bytes:
    return struct.pack(">dd", x, y)


def test_nested_cut_keeps_original_vector_and_exact_local_clock() -> None:
    motion = curve(
        (-0.0, 50),
        (tween(lms(0), lms(6), (-0.0, 50), (12, -6), Ease.OUT_QUAD),),
    )
    leaf = Clip(ms(6), (rect("line", (lms(-1), lms(7)), position=motion),))
    middle = Clip(ms(4), (leaf.place(id="inner", at=lms("-3/2")),))
    draw = scene(middle.place(id="outer", at=at_ms("10/3"))).lower()
    (drawable,) = draw.rects
    assert drawable.exact_window == (Fraction(10, 3), Fraction(22, 3))
    source = ClockDomain("independent", Unit.MILLISECONDS)
    reference = Curve(
        source,
        Vec2(-0.0, 50),
        (Tween(source.at(0), source.at(6), Vec2(-0.0, 50), Vec2(12, -6), Ease.OUT_QUAD),),
    ).prepare()
    prepared = draw.program.prepare()
    for global_time, side in (
        (Fraction(10, 3), Side.RIGHT),
        (Fraction(25, 6), Side.RIGHT),
        (Fraction(22, 3), Side.LEFT),
    ):
        sample = prepared.at(global_time, outputs=(drawable.center_ref,), side=side)[
            drawable.center_ref.id
        ]
        expected = reference.at(source.at(global_time - Fraction(11, 6)), side=side)
        assert bits(sample.x, sample.y) == bits(expected.x, expected.y)
    assert sum(type(s.operation) is BindingRead for s in draw.program.signals) == 1
    assert sum(type(s.operation) is Spatial for s in draw.program.signals) == 1


def test_signed_zero_and_provenance_partition_shared_definitions() -> None:
    def definition(zero: float, line: int) -> Clip:
        move = curve((zero, 0), (step(lms(4), (3, 4), source=SourceSpan("clip.py", line)),))
        return Clip(ms(9), (rect("星", (lms(1), lms(8)), position=move),))

    placements = [
        definition(zero, line).place(id=name, at=at_ms(i * 10))
        for i, (name, zero, line) in enumerate(
            (("one", -0.0, 2), ("two", +0.0, 2), ("three", -0.0, 3), ("four", -0.0, 2))
        )
    ]
    draw = scene(*placements).lower()
    binds = draw.program.bindings
    assert len(draw.program.curves) == len(draw.program.views) == 3
    assert len({b.placement_id for b in binds}) == 4
    assert binds[0].curve_id == binds[3].curve_id
    assert len({b.curve_id for b in binds[:3]}) == 3
    prepared = draw.program.prepare()
    for i, drawable in enumerate(draw.rects):
        value = prepared.at(i * 10 + 2, outputs=(drawable.center_ref,))[drawable.center_ref.id]
        assert bits(value.x, value.y) == bits(+0.0 if i == 1 else -0.0, +0.0)
    assert scene(placements[3]).lower().program.curves[0].id == binds[0].curve_id


def test_instance_order_and_namespace_survive_colliding_raw_global_name() -> None:
    child1 = rect("c", (lms(0), lms(4)), order=-1)
    child2 = replace(child1, id="b/c", order=3)
    local = Clip(ms(4), (child2, child1))
    first = local.place(id="a/b", at=at_ms(2), order=2)
    other = Clip(ms(4), (child2,)).place(id="a", at=at_ms(3), order=2)
    base = scene(first, other).lower()
    assert [r.exact_window for r in base.rects] == [(2, 6), (2, 6), (3, 7)]
    collision = rect(base.rects[0].id, (at_ms(0), at_ms(7)), order=1)
    new = scene(first, collision, other).lower()
    assert new.rects[1:] == base.rects
    assert len({r.id for r in new.rects}) == 4
    assert scene(collision).lower().rects[0] == new.rects[0]
    solo = scene(Clip(ms(4), (child1,)).place(id="a/b", at=at_ms(2))).lower()
    assert solo.rects[0] == base.rects[0]


def test_scope_checks_apply_before_visibility_pruning() -> None:
    with pytest.raises(TypeError):
        tween(lms(2), at_ms(3), 0, 1)
    with pytest.raises(TypeError):
        rect("r", (lms(2), lms(3)), position=curve((0, 0), (step(at_ms(2), (1, 1)),)))
    local = rect("r", (lms(10), lms(12)))
    with pytest.raises(TypeError):
        scene(local)
    with pytest.raises(TypeError):
        Clip(ms(3), (replace(local, during=(at_ms(10), at_ms(12))),))
    dead = replace(local, opacity=curve(0, (tween(lms(0), lms(8), 0, 1), step(lms(5), 0))))
    with pytest.raises(ValueError, match="Overlapping property writers"):
        scene(Clip(ms(3), (dead,)).place(id="layer", at=at_ms(9))).lower()
    empty = scene(Clip(ms(3), (local,)).place(id="layer", at=at_ms(9))).lower()
    assert (empty.start_ms, empty.end_ms, empty.rects) == (0, 0, ())
