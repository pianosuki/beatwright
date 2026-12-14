"""The author API preserves exact graph behavior and stable identities."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
from fractions import Fraction
from pathlib import Path

import pytest
from pytest import MonkeyPatch

from beatwright.author import Canvas, Curve, Ease, Rect, Scene, Transform, at_ms, curve, step, tween
from beatwright.compiler.worker import CodeContext
from beatwright.model.affine import Point
from beatwright.model.curves.values import Scalar
from beatwright.model.ir.signals import BindingRead, Spatial
from beatwright.model.temporal import Side, pulses
from beatwright.model.temporal.clock import Instant
from beatwright.runtime.scene import DrawScene


def rect(
    id: str = "r",
    *,
    position: Curve | tuple[float | str, float] = (10, 20),
    opacity: Curve | bool | float | str = 1,
    during: tuple[Instant, Instant] | None = None,
    order: int = 0,
) -> Rect:
    return Rect(
        id,
        during or (at_ms(100), at_ms(200)),
        20,
        10,
        "#112233",
        Transform(position),
        opacity,
        order,
    )


def scene(*items: Rect) -> Scene:
    return Scene("demo", Canvas(320, 180), items or (rect(),))


def test_build_context_offsets_use_captured_meter_and_keep_fractions(tmp_path: Path) -> None:
    project = {
        "sections": [],
        "imported_assets": {},
        "imported_fonts": {},
        "tempo_map": [
            {"start_ms": 0, "quarter_ms": 500},
            {"start_ms": 1000, "quarter_ms": 400, "numerator": 6, "denominator": 8},
        ],
    }
    ctx = CodeContext(project, {"phrases": []}, tmp_path, {})
    start = at_ms(0) + pulses(1)
    end = ctx.offset_beats(start, "4/3")
    assert end.resolve() == Fraction(3200, 3)
    assert ctx.offset_beats(end, "-4/3").resolve() == 500


def sample(draw: DrawScene, time: Fraction | int, side: Side | None = None) -> tuple[Point, Scalar]:
    prepared = draw.program.prepare()
    item = draw.rects[0]
    values = prepared.at(time, outputs=(item.center_ref, item.opacity_ref), side=side)
    return values[item.center_ref.id], values[item.opacity_ref.id]


def test_global_exact_offset_and_curve_boundaries() -> None:
    window = (at_ms(Fraction(100, 3)), at_ms(Fraction(400, 3)))
    motion = curve(
        (10, 20),
        (tween(window[0], at_ms(Fraction(250, 3)), (10, 20), (30, 40)), step(at_ms(100), (50, 60))),
    )
    fade = curve(0, (step(at_ms(Fraction(250, 3)), 1),))
    draw = scene(rect(position=motion, opacity=fade, during=window)).lower()
    assert (draw.start_ms, draw.end_ms) == (Fraction(100, 3), Fraction(400, 3))
    assert draw.program.placements[0].at.resolve() == Fraction(100, 3)
    assert draw.program.curves[0].definition.segments[0].start.value == 0
    assert draw.program.curves[0].definition.segments[0].end.value == 50
    assert isinstance(draw.program.signals[0].operation, BindingRead)
    assert any(isinstance(s.operation, Spatial) for s in draw.program.signals)
    left, alpha_left = sample(draw, Fraction(250, 3), Side.LEFT)
    right, alpha_right = sample(draw, Fraction(250, 3), Side.RIGHT)
    assert (left.x, left.y, alpha_left.value) == (30, 40, 0)
    assert (right.x, right.y, alpha_right.value) == (30, 40, 1)
    assert sample(draw, 100)[0].x == 50


def test_stable_ids_order_and_escaping() -> None:
    a, b = rect("a/b", order=2), rect("a", order=1)
    first = scene(a, b).lower()
    second = scene(b, a).lower()
    assert first.digest == second.digest
    assert [item.id for item in first.rects] == ["a", "a/b"]
    assert len({signal.id for signal in first.program.signals}) == len(first.program.signals)
    changed = scene(replace(a, transform=Transform((11, 20))), b).lower()
    assert first.rects[0].center_ref == changed.rects[0].center_ref
    assert first.rects[1].center_ref == changed.rects[1].center_ref
    animated = scene(replace(a, opacity=curve(1, (step(at_ms(150), 0),))), b).lower()
    assert first.rects[1].opacity_ref == animated.rects[1].opacity_ref
    opaque = replace(scene(rect("pulse/強")), id="scene/強?🥁").lower()
    assert opaque.id == "scene/強?🥁"
    with pytest.raises(ValueError, match="unique"):
        scene(a, replace(a, order=3))


def test_deep_freeze_and_windows() -> None:
    values = [10, 20]
    segments = [step(at_ms(150), [30, 40])]
    motion = curve(values, segments)
    items = [rect(position=motion)]
    author = Scene("demo", Canvas(320, 180), items)
    values[0] = 999
    segments.clear()
    items.clear()
    assert author.items[0].transform.position.default == (10, 20)
    assert author.items[0].transform.position.segments[0].value == (30, 40)
    with pytest.raises(FrozenInstanceError):
        author.items[0].width = 99
    staggered = scene(rect(), rect("other", during=(at_ms(120), at_ms(220)))).lower()
    assert staggered.version == 2
    assert [r.exact_window for r in staggered.rects] == [(100, 200), (120, 220)]


@pytest.mark.parametrize("bad", [True, float("nan"), float("inf"), "1"])
def test_numeric_failures(bad: bool | float | str) -> None:
    with pytest.raises((TypeError, ValueError)):
        rect(opacity=bad)
    with pytest.raises((TypeError, ValueError)):
        rect(position=(bad, 2))


def test_curve_type_range_and_export_shape() -> None:
    with pytest.raises((TypeError, ValueError)):
        rect(opacity=curve(0, (step(at_ms(150), 2),)))
    with pytest.raises((TypeError, ValueError)):
        rect(position=curve((0, 0), (step(at_ms(150), 1),)))
    with pytest.raises(TypeError):
        step(150, 1)
    outside = scene(rect(opacity=curve(0, (step(at_ms(250), 1),)))).lower()
    assert outside.program.curves[0].definition.segments[0].start.value == 150
    crossing = scene(
        rect(position=curve((0, 0), (tween(at_ms(50), at_ms(150), (0, 0), (100, 0)),)))
    ).lower()
    assert sample(crossing, 100)[0].x == 50
    draw = scene(
        rect(
            position=curve((0, 0), (tween(at_ms(100), at_ms(200), (0, 0), (100, 0), Ease.LINEAR),)),
            opacity=curve(0, (tween(at_ms(100), at_ms(200), 0, 1),)),
        )
    ).lower()
    assert draw.to_dict()["format"] == "beatwright.draw_scene"
    assert len(draw.program.bindings) == 2


def test_pooled_windows_are_disjoint_and_gate_their_opacity_segments() -> None:
    from beatwright.author import Image, at_ms, curve, tween

    a, b, c, d = at_ms(0), at_ms(500), at_ms(700), at_ms(1200)
    pooled = Image(
        "ring",
        [(a, b), (c, d)],
        64,
        64,
        "sha256:" + "a" * 64,
        opacity=curve(0, (tween(a, b, 0, 1), tween(c, d, 0, 1))),
    )
    assert pooled.during == (a, b)
    assert pooled.windows == ((c, d),)
    with pytest.raises(ValueError, match="must start after window 0 ends"):
        Image("touching", [(a, b), (b, c)], 64, 64, "sha256:" + "a" * 64)
    with pytest.raises(ValueError, match="window 1 requires a positive lifetime"):
        Image("backwards", [(a, b), (c, c)], 64, 64, "sha256:" + "a" * 64)
    with pytest.raises(ValueError, match="crosses a pooled window edge"):
        Image(
            "straddle",
            [(a, b), (c, d)],
            64,
            64,
            "sha256:" + "a" * 64,
            opacity=curve(0, (tween(a, d, 0, 1),)),
        )
    assert Image("plain", (a, b), 64, 64, "sha256:" + "a" * 64).windows == ()


def test_conflict_names_item_and_property() -> None:
    overlap = curve(0, (tween(at_ms(100), at_ms(160), 0, 1), step(at_ms(150), 0)))
    with pytest.raises(ValueError, match=r"Rect 'pulse/強' opacity: Overlapping property writers"):
        scene(rect("pulse/強", opacity=overlap)).lower()


def test_expansion_preflight_rejects_before_definition_hashing(monkeypatch: MonkeyPatch) -> None:
    from beatwright import author
    from beatwright.author import Clip, lms, ms

    definition = Clip(
        ms(1), tuple(Rect(str(i), (lms(0), lms(1)), 1, 1, "#123456") for i in range(1024))
    )

    def unexpected(*args: object) -> None:
        raise AssertionError("definition was hashed before admission")

    monkeypatch.setattr(author, "_signature", unexpected)
    with pytest.raises(ValueError, match="1024 authored nodes"):
        Scene("too_many", Canvas(960, 540), (definition.place(id="many", at=at_ms(0)),)).lower()


def test_public_scene_annotations_resolve() -> None:
    import typing

    hints = typing.get_type_hints(Scene.lower)
    assert "raster_target" in hints
    assert typing.get_type_hints(Scene.lower)["return"] is DrawScene
