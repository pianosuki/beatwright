"""Check what stays in a musical figure after leaving the playfield."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from beatwright.imports.phrases import spoke_figure
from beatwright.imports.rhythm import read_rhythm

if TYPE_CHECKING:
    from pathlib import Path

    from beatwright.imports.rhythm import HitObject


@pytest.fixture
def heads(tmp_path: Path) -> tuple[HitObject, ...]:
    source = tmp_path / "clockwise.osu"
    source.write_text(
        "osu file format v14\n[HitObjects]\n"
        "256,142,0,1,0\n356,192,100,1,0\n256,242,200,1,0\n206,192,300,1,0\n"
        "256,142,400,1,0\n"
    )
    return read_rhythm(source).active(0, 500)


def test_phrases_drop_origin_absolute_scale_and_rotation(heads: tuple[HitObject, ...]) -> None:
    shape = spoke_figure(heads, sides=4)
    assert shape.times == (0, 100, 200, 300, 400)
    assert shape.reach == (0.5, 1.0, 0.5, 0.5, 0.5)
    assert shape.step == 1 and shape.order == (0, 1, 2, 3, 0)
    shifted = tuple(
        replace(h, points=((-2 * y + 4, 2 * x - 3),)) for h in heads for x, y in (h.points[0],)
    )
    assert spoke_figure(shifted, sides=4, center=(-380, 509)) == shape
    other = spoke_figure(
        tuple(replace(h, points=((-h.points[0][0], h.points[0][1]),)) for h in heads),
        sides=4,
        center=(-256, 192),
    )
    assert other.step == -1 and other.order == (0, 3, 2, 1, 0)


def test_rounding_tolerance_is_a_fraction_of_a_spoke(heads: tuple[HitObject, ...]) -> None:
    sequence = (*heads[:2], replace(heads[2], points=((257.0, 242.0),)), *heads[3:])
    assert spoke_figure(sequence, sides=4).step == 1
    with pytest.raises(ValueError, match="200 ms"):
        spoke_figure(sequence, sides=4, tolerance=0.001)


def test_bad_wheel_or_selected_phrase(heads: tuple[HitObject, ...]) -> None:
    with pytest.raises(ValueError, match="three sides"):
        spoke_figure(heads, sides=2)
    with pytest.raises(ValueError, match="tolerance"):
        spoke_figure(heads, sides=4, tolerance=0.5)
    with pytest.raises(ValueError, match="at least as many"):
        spoke_figure(heads, sides=6)
    with pytest.raises(ValueError, match="nonzero radius"):
        spoke_figure(heads, sides=4, center=(256, 142))
    for bad in (
        replace(heads[1], time=0),
        replace(heads[1], points=heads[0].points),
        replace(heads[1], points=heads[2].points),
        replace(heads[1], kind="spinner"),
    ):
        with pytest.raises(ValueError, match="ms"):
            spoke_figure((heads[0], bad, *heads[2:]), sides=4)
