"""Delivered storyboards can keep the client's own decimal precision."""

from __future__ import annotations

import pytest

from beatwright.targets.osu.commands import compact_line
from beatwright.targets.osu.export import ExportProfile


def test_compact_line_rewrites_values_after_the_time_anchors() -> None:
    assert (
        compact_line(" M,0,0,14630,320.06781420904366,240.07662287197593", 3)
        == " M,0,0,14630,320.068,240.077"
    )
    assert compact_line(" _MX,0,0,0,1.0000000000000002", 3) == " _MX,0,0,0,1"
    assert compact_line(" V,0,100,200,0.5090000000000001,0.48350000000000004", 3) == (
        " V,0,100,200,0.509,0.484"
    )


def test_compact_line_keeps_integral_values_integral() -> None:
    assert compact_line(" F,0,0,0,1.0", 3) == " F,0,0,0,1"
    assert compact_line(" C,0,0,0,255,16,16", 3) == " C,0,0,0,255,16,16"
    assert compact_line(" M,0,0,0,0.0,-0.0004", 3) == " M,0,0,0,0,0"


def test_compact_line_moves_the_sprite_anchor_too() -> None:
    assert (
        compact_line('Sprite,Foreground,Centre,"sb/abc.png",329.9482211784503,215.338291834', 3)
        == 'Sprite,Foreground,Centre,"sb/abc.png",329.948,215.338'
    )


def test_compact_line_leaves_section_lines_alone() -> None:
    assert compact_line("//Storyboard Layer 4 (Overlay)", 3) == "//Storyboard Layer 4 (Overlay)"
    assert compact_line("[Events]", 3) == "[Events]"


def test_export_profile_validates_number_precision() -> None:
    assert ExportProfile(number_precision=3).number_precision == 3
    for value in (0, 10, -1, 3.0, True, "3"):
        with pytest.raises(ValueError):
            ExportProfile(number_precision=value)
