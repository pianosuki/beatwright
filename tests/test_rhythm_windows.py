"""The same song window works with geometry, keyboard notes and neither."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from beatwright.author.rhythm import Attack, Phrase
from beatwright.imports.rhythm import HitSample, read_mania, read_phrase, read_rhythm


def chart(tmp_path: Path, rows: str, keys: str = "4", mode: int = 3) -> Path:
    source = tmp_path / "chart.osu"
    source.write_text(
        f"""osu file format v14
[General]
Mode: {mode}
AudioFilename: absent.mp3
[Difficulty]
CircleSize: {keys}
SliderMultiplier:1
[TimingPoints]
0,500,4,2,1,80,1,0
1000,-10000,4,3,3,41,0,0
2005,500,4,1,2,65,1,0
2005,-50,4,2,4,76,0,0
[HitObjects]
{rows}
""",
        encoding="utf-8",
    )
    return source


def test_chord_order_and_independent_release_at_a_cut(tmp_path: Path) -> None:
    path = chart(
        tmp_path,
        """448,192,4000,1,0
64,192,2000,128,0,4000:0:0:0:0:
320,192,2000,1,8
192,192,2000,5,2
192,192,2000.5,1,0""",
    )
    phrase = read_phrase(path, 1000, 5000)
    assert phrase.source_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert (phrase.ruleset, phrase.columns) == ("mania", 4)
    assert [n.source_id for n in phrase.attacks] == [1, 2, 3, 4, 0]
    assert [n.column for n in phrase.chords[0]] == [0, 2, 1]
    assert [n.sound for n in phrase.chords[0]] == [0, 8, 2]
    assert len(phrase.chords) == 1
    hold = phrase.attacks[0]
    assert hold == Attack(1, 2000, "hold", 0, 4000, 0)
    inside = phrase.window(2500, 4000)
    assert inside == read_phrase(path, 2500, 4000)
    assert inside.sustains == inside.carry_in == (hold,)
    assert inside.releases == inside.attacks == inside.chords == ()
    cut = phrase.window(4000, 4001)
    assert cut.releases == (hold,)
    assert cut.sustains == ()
    assert cut.attacks == (Attack(0, 4000, "tap", column=3),)
    assert Phrase.from_data(json.loads(json.dumps(cut.to_data()))) == cut
    assert phrase.window(1000, 2000).attacks == ()
    with pytest.raises(ValueError, match="outside"):
        cut.window(3999, 4001)
    with pytest.raises(ValueError, match="expected osu!standard"):
        read_rhythm(path)


def test_mania_sample_inheritance_and_scroll_are_independent(tmp_path: Path) -> None:
    source = chart(
        tmp_path,
        """64,192,1000,128,0,2000:0:0:0:0:
192,192,1000,1,8
320,192,1100,132,2,1200.5:1:3:5:28:ghost.wav
448,192,1300,128,0,1100:0:0:0:0:
64,192,2200,128,0""",
    )
    hold, tap, custom, early, empty = read_mania(source).notes
    assert hold.sample == HitSample("soft", "soft", 4, 76)
    assert tap.sample == HitSample("drum", "drum", 3, 41)
    assert hold.scroll_speed == tap.scroll_speed == 0.01
    assert empty.scroll_speed == 2
    assert hold.attack.sv is None
    assert custom.attack.end_ms == 1200.5
    assert custom.sample == HitSample("normal", "drum", 5, 28, "ghost.wav")
    assert early.attack.end_ms == 1300
    assert empty.attack.end_ms == 2200
    phrase = read_phrase(source, 1200, 2201)
    assert [n.source_id for n in phrase.sustains] == [0, 2]
    assert [n.end_ms for n in phrase.releases] == [1200.5, 1300, 2000, 2200]


@pytest.mark.parametrize(
    ("size", "count", "columns"),
    [
        ("4.5", 4, [0, 0, 1, 3, 3]),
        ("5.5", 6, [0, 1, 1, 5, 5]),
        ("8", 8, [0, 1, 2, 7, 7]),
        ("11", 10, [0, 2, 2, 9, 9]),
        ("19", 18, [0, 4, 4, 17, 17]),
        ("0", 1, [0, 0, 0, 0, 0]),
    ],
)
def test_native_columns_match_lazer(
    tmp_path: Path, size: str, count: int, columns: list[int]
) -> None:
    rows = "\n".join(f"{x},0,1000,1,0" for x in (-1, 127.99, 128, 512, 600))
    native = read_mania(chart(tmp_path, rows, size))
    assert native.columns == count
    assert [note.attack.column for note in native.notes] == columns


def test_standard_span_keeps_only_the_head_as_an_attack(tmp_path: Path) -> None:
    path = chart(
        tmp_path,
        """64,192,0,2,0,L|264:192,2,200,8|0|2
256,192,4250,8,0,5250""",
        mode=0,
    )
    score = read_phrase(path, 0, 6000)
    assert score.attacks == (Attack(0, 0, "slider", 8, 2000, sv=1),)
    assert score.window(1000, 2100).releases == score.attacks
    assert not score.window(1000, 6000).attacks
    assert [c.kind for c in read_rhythm(path).objects[0].cues] == [
        "head",
        "tick",
        "repeat",
        "tick",
        "tail",
    ]


def test_positionless_adapter_and_old_orbit_file() -> None:
    event = Attack(7, 0.25, "breath", end_ms=900.75)
    score = Phrase.select("example.wind", [event], 100, 1000)
    assert score.releases == (event,)
    assert score == Phrase.from_data(score.to_data())
    old = {
        "start_ms": 0,
        "end_ms": 20,
        "attacks": [{"time_ms": 12, "kind": "circle", "sound": 2, "sv": None}],
    }
    assert Phrase.from_data(old).attacks == (Attack(0, 12, "circle", 2),)


@pytest.mark.parametrize(
    "row", ["0,192,1,128,0,NaN", "64,0,10,129,0", "0,0,0,2,0", "0,0,0,8,0", "0,0,0,1,16"]
)
def test_bad_native_notes_report_the_source(tmp_path: Path, row: str) -> None:
    with pytest.raises(ValueError, match=r"chart\.osu:\d+:"):
        read_phrase(chart(tmp_path, row), 0, 500)


@pytest.mark.parametrize("mode", [4, 10])
def test_other_rulesets_do_not_fall_back_to_standard(tmp_path: Path, mode: int) -> None:
    with pytest.raises(ValueError, match=f"got Mode {mode}"):
        read_phrase(chart(tmp_path, "0,0,0,1,0", mode=mode), 0, 100)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("time_ms", True),
        ("time_ms", float("nan")),
        ("end_ms", 1),
        ("column", 4),
        ("column", None),
        ("kind", "tap"),
        ("kind", "circle"),
        ("sv", float("inf")),
    ],
)
def test_bad_captured_notes_fail_before_projection(field: str, value: object) -> None:
    phrase = Phrase.select("mania", [Attack(1, 20, "hold", end_ms=80, column=2)], 0, 100, columns=4)
    data = phrase.to_data()
    data["attacks"][0][field] = value
    with pytest.raises(ValueError):
        Phrase.from_data(data)


def test_trailing_field_does_not_change_a_sample_filename(tmp_path: Path) -> None:
    path = chart(
        tmp_path, "460,192,2494,1,12,0:0:0:0:0:\n64,192,2600,128,8,2900:2:3:4:50:note.wav:"
    )
    tap, hold = read_mania(path).notes
    assert tap.sample.filename == "0"
    assert hold.sample == HitSample("soft", "drum", 4, 50, "note.wav")
