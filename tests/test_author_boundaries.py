"""Check edge cases in public author graphs against the original typed evaluator behavior."""

from __future__ import annotations

import struct
from dataclasses import replace
from fractions import Fraction

from beatwright.author import Canvas, Rect, Scene, Transform, at_ms, curve, step, tween
from beatwright.model.temporal import Side, ms


def _rect(identity: str, **fields: Transform | int | float) -> Rect:
    return Rect(
        id=identity,
        during=(at_ms(-3) + ms("1/2"), at_ms("5/2")),
        width=2,
        height=2,
        fill="#123456",
        **fields,
    )


def test_shared_vector_reuse_preserves_full_value_interpolation_and_directional_jumps() -> None:
    motion = curve(
        default=(9, 9),
        segments=(
            tween(at_ms(-5), at_ms(1), (-0.0, 0), (+0.0, 12)),
            step(at_ms(1), (7, 14)),
        ),
    )
    first = _rect("位置/..", transform=Transform(position=motion))
    second = replace(first, id="位置/../center")
    draw = Scene("two", Canvas(320, 180), (first, second)).lower()
    prepared = draw.program.prepare()
    roots = tuple(item.center_ref for item in draw.rects)
    assert roots[0] != roots[1]
    for time, side, expected_x, expected_y in (
        (Fraction(-2), None, 0.0, 6),
        (Fraction(1), Side.LEFT, +0.0, 12),
        (Fraction(1), Side.RIGHT, 7, 14),
        (Fraction(3, 2), None, 7, 14),
    ):
        states = prepared.at(time, outputs=roots, side=side)
        for root in roots:
            point = states[root.id]
            assert struct.pack(">d", point.x) == struct.pack(">d", expected_x)
            assert point.y == expected_y


def test_sibling_insertion_and_property_animation_keep_published_root_ids() -> None:
    first = _rect("é/../x", opacity=0.5, order=8)
    second = replace(first, id="e\u0301/../x")
    scene = Scene("🖌", Canvas(64, 64), (first, second))
    before = scene.lower()
    changed = replace(first, opacity=curve(0.5, (step(at_ms(0), 0),)))
    after = replace(scene, items=(_rect("new"), changed, second)).lower()
    assert [item.id for item in after.rects] == ["new", first.id, second.id]
    assert after.rects[1:] == before.rects
    assert len(set(after.output_ids)) == 6
