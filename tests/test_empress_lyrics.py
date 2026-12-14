"""The example's native lyric system binds reviewed cues to project cues."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.slow

ROOT = Path(__file__).resolve().parents[1] / "examples" / "the-empress" / "template"
sys.path.insert(0, str(ROOT))

from scenes import lyric_layout, lyric_motion, lyrics, score

from beatwright.compiler.worker import CodeContext
from beatwright.project import add_track, import_timing, init_project, load_project, patch_word


def test_edit_moves_one_attack_and_preserves_the_reviewed_layout(tmp_path: Path) -> None:
    def rows(name: str) -> list[dict[str, str]]:
        with (ROOT / "data" / name).open(encoding="utf-8", newline="") as source:
            return list(csv.DictReader(source))

    first_line = [row for row in rows("lyric_cues.csv") if row["line_id"] == "L01"]
    layout = lyric_layout.word_table(first_line, rows("lyric_phrases.csv")[:1], ROOT / "fonts")
    directory = tmp_path / "project"
    init_project(directory, "empress")
    track = add_track(directory, 0, "Lead", "#e55f44", "lead")
    source = tmp_path / "timing.json"
    line = [
        {"text": row["word"], "onset_ms": int(row["start_ms"]), "release_ms": int(row["end_ms"])}
        for row in first_line
    ]
    source.write_text(json.dumps({"schema_version": 1, "phrases": [line]}))
    import_timing(directory, 1, track["track"]["id"], source)
    name = "data/lyric_words.json"
    (directory / "data").mkdir()
    (directory / name).write_text(json.dumps(layout))

    def capture() -> CodeContext:
        return CodeContext(*load_project(directory), directory, {name: {"kind": "file"}})

    before = lyrics.load_words(capture())
    original = before[2]
    assert original.text == "free"
    assert original.cue.start_ms == 43532
    patch_word(directory, 2, original.text_id, {"onset_ms": 43652, "release_ms": 43920})
    after = lyrics.load_words(capture())
    assert before[:2] == after[:2] and before[3:] == after[3:]
    assert after[2].text_id == original.text_id
    assert after[2].cue == lyrics.Cue("L01W03", 786, 791, 43652, 43920)
    phrase = lyrics.Phrase("L01", original.section, tuple(after))
    tracks = lyric_motion._word_commands(after[2], phrase, 46000, 46500, "face", {})
    assert min(track.start for track in tracks) == 43652


def test_each_motion_family_has_its_own_builder() -> None:
    def builder(motion: str, layer: str = "face") -> object:
        ctx = SimpleNamespace(params=score.motion(motion), layer=layer)
        return lyric_motion._style_builder(ctx)

    assert builder("pressure") is lyric_motion._style_verse
    assert builder("invocation") is lyric_motion._style_chorus1
    assert builder("sovereign") is lyric_motion._style_chorus2
    assert builder("collapse") is lyric_motion._style_stressed
    assert builder("gravity") is lyric_motion._style_bridge
    assert builder("ashes") is lyric_motion._style_outro
    assert builder("overthrow", layer="crown-outline") is lyric_motion._style_crown
    assert builder("monument") is lyric_motion._style_fire
    assert builder("inferno") is lyric_motion._style_fire
