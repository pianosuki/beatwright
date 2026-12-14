"""The example clock reproduces The Empress timing exactly."""

from __future__ import annotations

import importlib.util
import json
from itertools import pairwise
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "examples" / "the-empress" / "template"
CLOCK = importlib.util.spec_from_file_location("empress_clock", ROOT / "scenes" / "clock.py")


def clock() -> object:
    module = importlib.util.module_from_spec(CLOCK)
    assert CLOCK.loader is not None
    CLOCK.loader.exec_module(module)
    return module


def evidence() -> dict[str, list[int]]:
    return json.loads((ROOT / "data" / "map-anchors.json").read_text())


def test_tick_arithmetic_matches_the_map() -> None:
    module = clock()
    assert module.tick_ms(0) == -23
    assert module.tick_ms(4416) == 245310
    assert {module.tick_ms(t) - module.tick_ms(t - 1) for t in range(1, 200)} == {55, 56}
    # One quarter note at 270 BPM.
    assert module.tick_ms(4) - module.tick_ms(0) == 222


def test_literal_anchors_override_the_ideal_grid() -> None:
    module = clock()
    overrides = module.anchors(evidence())
    assert overrides[module.tick_at(143976)] == 143976
    assert overrides[module.tick_at(207976)] == 207976
    assert module.tick_ms(module.tick_at(143976), overrides) == 143976
    assert module.tick_ms(module.tick_at(245310), overrides) == 245310


def test_every_reviewed_cue_round_trips_through_the_clock() -> None:
    module = clock()
    overrides = module.anchors(evidence())
    table = module.cues((ROOT / "data" / "lyric_cues.csv").read_text())
    assert len(table) == 339
    for cue in table:
        assert module.tick_at(cue["start_ms"]) == cue["start_tick"]
        assert module.tick_ms(cue["start_tick"], overrides) == cue["start_ms"]
        assert module.tick_at(cue["end_ms"]) == cue["end_tick"]
        assert cue["end_tick"] >= cue["start_tick"]


def test_sections_cover_the_song_in_order() -> None:
    module = clock()
    table = module.sections((ROOT / "data" / "sections.csv").read_text())
    assert len(table) == 27
    assert table[0]["start_ms"] == 0
    assert table[-1]["end_ms"] == 275532
    for first, second in pairwise(table):
        assert first["end_ms"] == second["start_ms"]
