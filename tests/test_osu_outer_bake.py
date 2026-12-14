"""Outer fade extraction retains zero-start artwork and nested alpha ordering."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from beatwright.targets.osu.bake import _appearance_frame
from beatwright.targets.osu.commands import DrawOsuUnsupported, ScalarTrack


def operation(kind: str, identity: str) -> SimpleNamespace:
    return SimpleNamespace(
        outer_opacity=SimpleNamespace(
            kind=kind, id=identity, track=ScalarTrack(0, ((1, 1, 0.5, 0.5),), (0, 0.5))
        )
    )


def test_zero_start_outer_pass_normalization_keeps_inner_alpha_and_input_frame() -> None:
    frame = {
        "drawables": [{"id": "leaf", "opacity": 0.25}],
        "passes": [{"id": "outer", "opacity": 0}, {"id": "inner", "opacity": 0.5}],
    }
    normalized = _appearance_frame(operation("pass", "outer"), frame)
    assert normalized["passes"] == [
        {"id": "outer", "opacity": 1},
        {"id": "inner", "opacity": 0.5},
    ]
    assert normalized["drawables"] == frame["drawables"]
    assert frame["passes"][0]["opacity"] == 0


def test_zero_start_drawable_normalization_keeps_ordered_glyph_paint_alpha() -> None:
    frame = {
        "drawables": [{"id": "word", "opacity": 0, "paints": [{"a": 0.2}, {"a": 0.8}]}],
        "passes": [],
    }
    normalized = _appearance_frame(operation("drawable", "word"), frame)
    assert normalized["drawables"][0]["opacity"] == 1
    assert normalized["drawables"][0]["paints"] == frame["drawables"][0]["paints"]
    assert frame["drawables"][0]["opacity"] == 0


@pytest.mark.parametrize("rows", [[], [{"id": "outer"}, {"id": "outer"}]])
def test_outer_target_must_exist_exactly_once(rows: list[dict[str, object]] | list[object]) -> None:
    with pytest.raises(DrawOsuUnsupported, match="missing or duplicated"):
        _appearance_frame(operation("pass", "outer"), {"passes": rows, "drawables": []})
