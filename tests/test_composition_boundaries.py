"""Composition boundaries for reusable clip clocks, nested ordering and physical surfaces."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest

from beatwright.author import (
    Canvas,
    Clip,
    Group,
    Image,
    Rect,
    Scene,
    Text,
    Transform,
    at_ms,
    curve,
    lms,
    ms,
    srgb,
    tween,
)
from beatwright.model import JsonObject
from beatwright.model.composition import pass_identity, surface_admission, validate_composition
from beatwright.render.text import prepare_text
from beatwright.runtime.scene import ImageAsset
from test_draw_scene import scene as original_rect_scene

PROFILE = "encoded_srgb_source_over_v1"


def test_clip_snapshot_round_trip_keeps_exact_timing() -> None:
    from beatwright.runtime.scene import validate_draw_scene

    window = (lms(0), lms(8))
    move = curve((0, 0), (tween(*window, (0, 0), (4, 8)),))
    art = Rect("line", window, 4, 2, "#ff8001", Transform(position=move))
    canvas = Canvas(64, 64)
    placement = {"id": "place/星", "at": at_ms("3/2")}
    simple = Scene("compat", canvas, (Clip(ms(8), (art,)).place(**placement),)).lower()
    sprite = Image("sprite", window, 3, 4, "sha256:" + "b" * 64, Transform(position=(3, 7)))
    group = Group("callout", window, (art, sprite), opacity=0.5)
    affine = Scene("compat", canvas, (Clip(ms(8), (group,)).place(**placement),)).lower(
        asset_resolver=lambda ref: ImageAsset(ref, "c" * 64, 3, 4)
    )
    for draw in (original_rect_scene(), simple, affine):
        snapshot = draw.to_dict()
        assert validate_draw_scene(snapshot).to_dict() == snapshot
    for draw in (simple, affine):
        assert draw.start_ms == Fraction(3, 2)
        assert draw.end_ms == Fraction(19, 2)


def test_animated_paint_after_text_uses_original_placed_clock(tmp_path: Path) -> None:
    window = (lms(0), lms(8))
    black, white = srgb("#000000"), srgb("#ffffff")
    text = Text("line", window, text="A")
    paint = curve(black, (tween(*window, black, white),))
    line = Rect("underline", window, 10, 2, paint, order=1)
    group = Group("callout", window, (text, line), tint=srgb("#00ffff"))
    clip = Clip(ms(8), (group,))
    origins = (Fraction(3, 2), Fraction(43, 2))
    placements = tuple(clip.place(id=f"phrase{i}", at=at_ms(t)) for i, t in enumerate(origins))
    draw = Scene("lyrics", Canvas(64, 64), placements, compositing_profile=PROFILE).lower(
        text_resolver=lambda request: prepare_text(tmp_path, request, {})
    )
    prepared = draw.program.prepare()
    for index, origin in enumerate(origins):
        label, underline = draw.rects[index * 2 : index * 2 + 2]
        assert label.kind == "image"
        assert underline.source_path == (f"phrase{index}", "callout", "underline")
        assert underline.exact_window == (origin, origin + 8)
        sampled = prepared.at(origin + 2, outputs=(underline.color_ref,))
        actual = sampled[underline.color_ref.id]
        assert (actual.r, actual.g, actual.b, actual.a) == (0, 0.25, 0.25, 1)


def _pass(
    path: tuple[str, str, str] | tuple[str, str] | tuple[str],
    first: int,
    end: int,
    parent: tuple[str, str] | tuple[str] | None = None,
) -> JsonObject:
    return {
        "id": pass_identity(path),
        "source_path": list(path),
        "parent_id": pass_identity(parent) if parent else None,
        "first": first,
        "end": end,
        "opacity_ref": "opacity",
        "bounds": {"x": 0, "y": 0, "width": 3, "height": 5},
    }


def test_equal_intervals_require_actual_ancestry_and_canonical_order() -> None:
    outer = ("callout/星",)
    inner = (*outer, "ink")
    rows = [{"source_path": [*inner, "fg"]}, {"source_path": [*inner, "bg"]}]
    first, second = _pass(outer, 0, 2), _pass(inner, 0, 2, outer)
    checked = validate_composition({"profile": PROFILE, "passes": [first, second]}, rows)
    assert checked.passes[1].parent_id == checked.passes[0].id
    malformed = [
        [second, first],
        [first, {**second, "parent_id": None}],
        [first, {**second, "end": 1}],
        [first, second, _pass((*inner, "fg"), 0, 1, inner)],
    ]
    for passes in malformed:
        with pytest.raises(ValueError):
            validate_composition({"profile": PROFILE, "passes": passes}, rows)


def test_fractional_device_fit_charges_every_covered_pixel_and_releases_siblings() -> None:
    # 3x5 into 10x8 gives scale 8/5, x offset 13/5. Parent spans x=2..7.
    whole = _pass(("first",), 0, 1)
    nested = {
        **_pass(("first", "child"), 0, 1, ("first",)),
        "bounds": {"x": -1, "y": 1, "width": 2, "height": 2},
    }
    outside = {
        **_pass(("first", "child", "off"), 0, 1, ("first", "child")),
        "bounds": {"x": 2, "y": 0, "width": 1, "height": 5},
    }
    sibling = _pass(("second",), 1, 2)
    admitted = surface_admission(
        3, 5, [whole, nested, outside, sibling], output_width=10, output_height=8
    )
    # Parent occupies 6*8, child occupies x=2..4, y=1..4. Sibling reuses that space.
    assert admitted == {"peak_pixels": 80 + 48 + 12, "work_pixels": 48 + 12 + 48}
