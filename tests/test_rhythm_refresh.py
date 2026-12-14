"""Capture provenance, custom readers and edits across map revisions."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, replace
from pathlib import Path
from zipfile import ZipFile

import pytest

from beatwright.author.rhythm import Attack, Drum, Phrase, Subdivision
from beatwright.imports.beatmap import init_from_osu, rhythm_report
from beatwright.imports.capture import Capture, Events, RhythmAdapter, capture_bytes
from beatwright.imports.refresh import compare_captures, refresh_rhythm
from beatwright.imports.rhythm import native_rulesets, read_capture


def _wind(data: bytes) -> Events:
    notes = (
        Attack(i, int(row), "reed", end_ms=int(row) + 80) for i, row in enumerate(data.splitlines())
    )
    return Events(notes, (Subdivision(0, 0, 90, "echo"),))


WIND = RhythmAdapter("study.wind", "2.1", "times-v1", _wind, ("reed",), ("reed",), ("echo",))


def test_fifth_reader_takes_only_bytes_and_uses_the_common_clock() -> None:
    data = b"10\n60\n60\n120"
    capture = capture_bytes(WIND, data, 50, 120)
    assert capture == Capture.from_data(json.loads(json.dumps(capture.to_data())))
    phrase = capture.phrase
    assert phrase.source_sha256 == hashlib.sha256(data).hexdigest()
    assert [n.source_id for n in phrase.carry_in] == [0]
    assert phrase.chords == (phrase.attacks,)
    assert len(phrase.attacks) == 2 and phrase.attacks[0].column is None
    assert phrase.subdivisions[0].time_ms == 90 and phrase.releases == phrase.carry_in
    assert capture.requested_ruleset == capture.authored_ruleset == "study.wind"
    assert capture.adapter_version == "2.1"
    assert WIND.describe()["spans"] == ["reed"]
    assert all(d["ruleset"] != "study.wind" for d in native_rulesets())
    assert Phrase.from_data(phrase.to_data()) == phrase
    with pytest.raises(ValueError, match="matching"):
        replace(capture, requested_ruleset="osu")


@pytest.mark.parametrize(
    "events",
    [
        Events([Attack(1, 5, "other")]),
        Events([Attack(1, 5, "reed")]),
        Events([Attack(1, 5, "reed", end_ms=6), Attack(1, 50, "reed", end_ms=60)]),
        Events([], [Subdivision(0, 0, 10, "other")]),
        Events([], columns=2),
    ],
)
def test_invalid_reader_output_fails_even_before_the_window(events: Events) -> None:
    with pytest.raises(ValueError):
        capture_bytes(replace(WIND, decode=lambda _: events), b"", 100, 200)


def test_bad_declarations_and_damaged_receipts() -> None:
    with pytest.raises(ValueError, match="span"):
        replace(WIND, attacks=("other",))
    with pytest.raises(ValueError, match="unique"):
        replace(WIND, subdivisions=("echo", "echo"))
    with pytest.raises(ValueError, match="version"):
        replace(WIND, version="")
    receipt = capture_bytes(WIND, b"0", 0, 100).to_data()
    receipt["phrase"]["attacks"][0]["sound"] = 8
    with pytest.raises(ValueError, match="changed"):
        Capture.from_data(receipt)


def _capture(*notes: Attack, digest: str = "a", columns: int | None = None) -> Capture:
    mode = "mania" if columns else "osu"
    phrase = Phrase.select(mode, notes, 100, 600, columns=columns, source_sha256=digest * 64)
    return Capture(phrase, mode, mode, "1", "osu-v14")


def test_reindex_preserves_edits_and_carry_and_updates_other_fields() -> None:
    span = Attack(2, 0, "slider", end_ms=170, sv=1)
    first = Attack(3, 200, "circle")
    last = Attack(4, 400, "circle")
    base = _capture(span, first, last)
    local = replace(
        base.phrase, carry_in=(replace(span, sound=4),), attacks=(replace(first, time_ms=210),)
    )
    incoming = _capture(
        replace(span, source_id=5, end_ms=180),
        Attack(6, 150, "circle"),
        replace(first, source_id=7, sound=2),
        replace(last, source_id=8),
        digest="b",
    )
    preview = compare_captures(base, local, incoming)
    assert preview.report["clean"] and preview.report["renumbered"] == 3
    assert preview.merged and preview.merged.carry_in == (
        replace(span, source_id=5, sound=4, end_ms=180),
    )
    assert preview.merged.attacks == (Attack(6, 150, "circle"), Attack(7, 210, "circle", 2))
    assert preview.merged.source_sha256 == incoming.phrase.source_sha256
    assert len(preview.report["edits"]) == 3


def test_mania_never_applies_by_id_or_chord_order() -> None:
    a, b = Attack(0, 200, "tap", column=0), Attack(1, 200, "tap", column=2)
    base = _capture(a, b, columns=4)
    local = replace(base.phrase, attacks=(replace(a, sound=8), b))
    incoming = _capture(replace(b, source_id=0), replace(a, source_id=1), columns=4, digest="c")
    review = compare_captures(base, local, incoming)
    assert review.merged and [n.sound for n in review.merged.attacks] == [0, 8]
    assert compare_captures(base, local, _capture(a, b, columns=5, digest="b")).merged is None
    reordered = replace(local, attacks=local.attacks[::-1])
    assert compare_captures(base, reordered, incoming).merged is None
    assert compare_captures(base, reordered, base).merged == reordered


@pytest.mark.parametrize(
    ("replacement", "reason"),
    [
        ((), "missing_anchor"),
        ((Attack(0, 210, "circle"),), "missing_anchor"),
        ((Attack(0, 200, "circle", 2),), "both_edited"),
        ((Attack(0, 200, "circle"), Attack(1, 200, "circle")), "ambiguous_anchor"),
    ],
)
def test_unsafe_matches_have_no_export(
    tmp_path: Path, replacement: tuple[Attack, ...], reason: str
) -> None:
    base = _capture(Attack(0, 200, "circle"))
    local = replace(base.phrase, attacks=(Attack(0, 200, "circle", 8),))
    incoming = _capture(*replacement, digest="b")
    preview = compare_captures(base, local, incoming)
    assert preview.merged is None and preview.report["conflicts"][0]["reason"] == reason
    if replacement and replacement[0].time_ms == 210:
        assert preview.report["possible_moves"][0]["before"]["time_ms"] == 200
    with pytest.raises(ValueError, match="conflicts"):
        preview.export(tmp_path / "out", preview.report["review_sha256"])
    assert not (tmp_path / "out").exists()


def test_shared_change_local_addition_and_suppression() -> None:
    base = _capture(Attack(0, 200, "circle"))
    edit = Attack(0, 200, "circle", 2)
    local = replace(base.phrase, attacks=(edit,))
    latest = _capture(edit, digest="b")
    assert compare_captures(base, local, latest).merged == latest.phrase
    assert compare_captures(base, replace(local, attacks=()), latest).merged is None
    assert (
        compare_captures(
            base, replace(local, attacks=(edit, Attack(1, 300, "circle"))), latest
        ).merged
        is None
    )
    moved = _capture(replace(edit, time_ms=210), digest="c")
    assert compare_captures(base, replace(local, attacks=()), moved).merged is None


def test_generated_cues_and_changed_decoder_are_never_silently_reset() -> None:
    base = capture_bytes(WIND, b"10\n200", 0, 400)
    local = replace(base.phrase, subdivisions=())
    latest = capture_bytes(WIND, b"10\n180", 0, 400)
    assert compare_captures(base, local, latest).merged is None
    assert compare_captures(base, base.phrase, latest).merged == latest.phrase
    with pytest.raises(ValueError, match="version"):
        compare_captures(base, local, replace(latest, adapter_version="3"))
    with pytest.raises(ValueError, match="windows"):
        compare_captures(base, local, replace(latest, phrase=latest.phrase.window(1, 400)))


MAP = "osu file format v14\n[General]\nMode:0\n[TimingPoints]\n0,500,4,1,0,100,1,0\n[HitObjects]\n"
ROW = "10,20,220,1,0\n"


def test_archived_refresh_tracks_exact_member_and_never_runs_scene(tmp_path: Path) -> None:
    chart = tmp_path / "maps.osz"
    project = tmp_path / "scene"

    def archive(rows: str) -> None:
        with ZipFile(chart, "w") as file:
            file.writestr("other.osu", MAP)
            file.writestr("scores/main.osu", MAP + rows)

    archive(ROW)
    init_from_osu(project, chart, difficulty="scores/main.osu", start_ms=0, end_ms=800)
    (project / "scenes/main.py").write_text("raise RuntimeError('must never execute')")
    archive("10,20,150,1,0\n" + ROW)
    before = {f: f.read_bytes() for f in project.rglob("*") if f.is_file()}
    report = refresh_rhythm(project, chart)
    assert report["member"] == "scores/main.osu" and len(report["inserted"]) == 1
    with pytest.raises(ValueError, match="outside"):
        refresh_rhythm(project, chart, output=project / "bad", accept=report["review_sha256"])
    archive(ROW)
    with pytest.raises(ValueError, match="review has changed"):
        refresh_rhythm(project, chart, output=tmp_path / "new", accept=report["review_sha256"])
    assert before == {f: f.read_bytes() for f in project.rglob("*") if f.is_file()}
    assert not (tmp_path / "new").exists()


def test_older_v1_needs_the_exact_original_bytes(tmp_path: Path) -> None:
    source = tmp_path / "old.osu"
    source.write_text(MAP + ROW)
    revised = tmp_path / "new.osu"
    revised.write_text(MAP)
    folder = tmp_path / "older"
    (folder / "data").mkdir(parents=True)
    path = folder / "data/phrase.json"
    raw = rhythm_report(source, 0, 500)["phrase"]
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="--base"):
        refresh_rhythm(folder, revised)
    with pytest.raises(ValueError, match="original capture"):
        refresh_rhythm(folder, revised, base_path=revised)
    assert refresh_rhythm(folder, revised, base_path=source)["removed"] == raw["attacks"]
    with pytest.raises(ValueError, match="Conversion"):
        read_capture(source, 0, 500, ruleset="catch")
    path.write_text(json.dumps({**raw, "unknown": 1}))
    with pytest.raises(ValueError, match="extra fields"):
        refresh_rhythm(folder, revised, base_path=source)
    path.write_text('{"ruleset":"one","ruleset":"two"}')
    with pytest.raises(ValueError, match="Duplicate field"):
        refresh_rhythm(folder, revised, base_path=source)


def test_flat_records_keep_the_complete_v1_field_order_and_independent_drums() -> None:
    for note in (
        Attack(0, 0, "circle"),
        Attack(1, 1.25, "slider", sv=2, end_ms=200),
        Attack(2, 3, "tap", column=1),
        Attack(3, 12, "hit", drum=Drum("rim", strong=True)),
        Attack(4, 14, "swell", end_ms=500, drum=Drum(required_hits=6)),
    ):
        expected = asdict(note)
        if note.drum is None:
            del expected["drum"]
        actual = note.to_data()
        assert json.dumps(actual) == json.dumps(expected)
        if note.drum:
            actual["drum"]["strong"] = not note.drum.strong
            assert note.to_data() == expected
    child = Subdivision(1, 2, 25.25, "roll_tick")
    assert json.dumps(child.to_data()) == json.dumps(asdict(child))
