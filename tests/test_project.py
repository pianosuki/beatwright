import hashlib
import json
from pathlib import Path

import pytest

from beatwright.imports.beatmap import read_beatmap
from beatwright.project import (
    ConflictError,
    add_track,
    import_lyrics,
    import_lyrics_text,
    import_timing,
    init_project,
    load_project,
    move_track,
    patch_track,
    patch_word,
    put_project_settings,
    put_tempo_map,
    reimport_lyrics_text,
    remove_track,
    snapshot,
    timeline_source_sha256,
    undo,
)
from beatwright.project.clock import TempoChange


def test_timing_import_keeps_exact_japanese_cues_and_source_provenance(tmp_path: Path) -> None:
    root = tmp_path / "曲の作業"
    init_project(root, "曲")
    track = add_track(root, 0, "歌詞", language="ja")["track"]["id"]
    source = tmp_path / "同期.json"
    raw = json.dumps(
        {
            "schema_version": 1,
            "phrases": [
                [
                    {"text": "夜明け", "onset_ms": -17, "release_ms": 129},
                    {"text": "まで", "onset_ms": 131, "release_ms": 403},
                ]
            ],
        },
        ensure_ascii=False,
    ).encode("utf-8-sig")
    source.write_bytes(raw)
    result = import_timing(root, 1, track, source)
    (phrase,) = snapshot(root)["lyrics"]["phrases"]
    assert result["phrase_ids"] == [phrase["id"]]
    assert phrase["source_hash"] == hashlib.sha256(raw).hexdigest()
    assert phrase["source_line"] == 1
    assert phrase["source_name"] == str(source)
    first, second = phrase["words"]
    assert (first["text"], first["onset_ms"], first["release_ms"]) == ("夜明け", -17, 129)
    assert (second["text"], second["onset_ms"], second["release_ms"]) == ("まで", 131, 403)
    assert first["review_status"] == "proposed"
    assert first["evidence"] == {"method": "explicit_timing_import"}
    with pytest.raises(ValueError, match="already imported"):
        import_timing(root, 2, track, source)
    with pytest.raises(ValueError, match="patch-word"):
        reimport_lyrics_text(root, 2, track, "別の歌詞", str(source))
    patch_word(root, 2, first["id"], {"onset_ms": -19})
    assert snapshot(root)["lyrics"]["phrases"][0]["words"][0]["onset_ms"] == -19
    assert source.read_bytes() == raw


def test_character_import_records_the_mode_and_reimport_keeps_it(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init_project(root, "Japanese lyrics")
    track = add_track(root, 0, "歌詞", language="ja")["track"]["id"]
    import_lyrics_text(
        root, 1, track, "夜明け か\u3099\n", source_name="song.txt", split_mode="character"
    )
    phrase = snapshot(root)["lyrics"]["phrases"][0]
    assert phrase["split_mode"] == "character"
    assert [word["text"] for word in phrase["words"]] == ["夜", "明", "け", "か\u3099"]
    reimport_lyrics_text(root, 2, track, "夜明け か\u3099\n", "song.txt")
    phrase = snapshot(root)["lyrics"]["phrases"][0]
    assert [word["text"] for word in phrase["words"]] == ["夜", "明", "け", "か\u3099"]
    assert phrase["split_mode"] == "character"


def test_timing_import_rejects_later_invalid_cue_without_partial_write(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init_project(root, "Timed lyrics")
    track = add_track(root, 0, "Lyrics")["track"]["id"]
    source = tmp_path / "timing.json"
    source.write_text(
        '{"schema_version":1,"phrases":['
        '[{"text":"first","onset_ms":1,"release_ms":17}],'
        '[{"text":"second","onset_ms":true,"release_ms":44}]]}',
        encoding="utf-8",
    )
    before = snapshot(root)
    with pytest.raises(ValueError, match="integer onset and release"):
        import_timing(root, 1, track, source)
    assert snapshot(root) == before


def test_two_tracks_can_overlap_and_edits_survive_reload(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init_project(root, "Independent song", tempo=[TempoChange(0, 500, 6, 8)])
    lead = add_track(root, 0, "Lead")["track"]["id"]
    harmony = add_track(root, 1, "Harmony")["track"]["id"]
    source = tmp_path / "lyrics.txt"
    source.write_text("first light\n", encoding="utf-8")
    import_lyrics(root, 2, lead, source, 0)
    import_lyrics(root, 3, harmony, source, 0)
    before = snapshot(root)
    assert not before["issues"]
    word = before["lyrics"]["phrases"][0]["words"][0]
    patch_word(
        root,
        4,
        word["id"],
        {"text": "First", "release_ms": 400, "lead_in_ms": 100, "lead_out_ms": 50},
    )
    after = snapshot(root)
    edited = after["lyrics"]["phrases"][0]["words"][0]
    assert edited["id"] == word["id"]
    assert edited["text"] == "First"
    assert edited["release_ms"] == 400
    assert edited["review_status"] == "reviewed"
    assert after["project"]["revision"] == 5
    with pytest.raises(ConflictError):
        patch_word(root, 4, word["id"], {"text": "stale"})


def test_track_metadata_is_revisioned_and_does_not_change_cues(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init_project(root, "Tracks")
    track = add_track(root, 0, "Lead")["track"]
    import_lyrics_text(root, 1, track["id"], "one two\n", source_name="lead.txt")
    before = snapshot(root)["lyrics"]
    patch_track(
        root,
        2,
        track["id"],
        {
            "name": "Harmony",
            "color": "#aabbcc",
            "role": "harmony",
            "language": "pt-BR",
            "visible": False,
        },
    )
    after = snapshot(root)
    assert after["lyrics"]["phrases"] == before["phrases"]
    assert after["project"]["tracks"][0] == {
        "id": track["id"],
        "name": "Harmony",
        "color": "#aabbcc",
        "role": "harmony",
        "language": "pt-BR",
        "visible": False,
    }
    with pytest.raises(ConflictError):
        patch_track(root, 2, track["id"], {"visible": True})
    with pytest.raises(ValueError, match="language"):
        patch_track(root, 3, track["id"], {"language": "bad tag!"})
    assert snapshot(root)["project"]["revision"] == 3


def test_project_settings_are_revisioned_and_restore_on_undo(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init_project(root, "Original")
    result = put_project_settings(root, 0, {"name": "Renamed", "snap_divisor": 8})
    assert result["revision"] == 1
    state = snapshot(root)
    assert state["project"]["name"] == "Renamed"
    assert state["project"]["settings"]["snap_divisor"] == 8
    with pytest.raises(ConflictError):
        put_project_settings(root, 0, {"name": "Stale"})
    with pytest.raises(ValueError, match="snap subdivision"):
        put_project_settings(root, 1, {"snap_divisor": 5})
    assert snapshot(root)["project"]["revision"] == 1
    undo(root, 1)
    restored = snapshot(root)["project"]
    assert restored["name"] == "Original"
    assert restored["settings"]["snap_divisor"] == 2


def test_track_order_and_removal_preserve_other_tracks_and_undo(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init_project(root, "Tracks")
    lead = add_track(root, 0, "Lead")["track"]["id"]
    harmony = add_track(root, 1, "Harmony")["track"]["id"]
    import_lyrics_text(root, 2, lead, "one two\n", source_name="lead.txt")
    import_lyrics_text(root, 3, harmony, "different words\n", source_name="harmony.txt")
    before = snapshot(root)["lyrics"]["phrases"]
    assert move_track(root, 4, harmony, "up")["track_ids"] == [harmony, lead]
    assert snapshot(root)["lyrics"]["phrases"] == before
    with pytest.raises(ValueError, match="already at the edge"):
        move_track(root, 5, harmony, "up")
    with pytest.raises(ValueError, match="confirm their removal"):
        remove_track(root, 5, lead)
    assert snapshot(root)["project"]["revision"] == 5
    result = remove_track(root, 5, lead, True)
    assert result["removed_phrase_count"] == 1
    after = snapshot(root)
    assert [track["id"] for track in after["project"]["tracks"]] == [harmony]
    assert after["lyrics"]["phrases"] == [before[1]]
    assert not after["issues"]
    undo(root, 6)
    restored = snapshot(root)
    assert [track["id"] for track in restored["project"]["tracks"]] == [harmony, lead]
    assert restored["lyrics"]["phrases"] == before


def test_same_track_core_overlap_is_reported(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init_project(root, "Overlap")
    track = add_track(root, 0, "Lead")["track"]["id"]
    source = tmp_path / "lyrics.txt"
    source.write_text("one two\n", encoding="utf-8")
    import_lyrics(root, 1, track, source)
    first = snapshot(root)["lyrics"]["phrases"][0]["words"][0]
    patch_word(root, 2, first["id"], {"release_ms": 750})
    assert snapshot(root)["issues"][0]["kind"] == "core_overlap"


def test_browser_text_import_keeps_source_name_and_original_content(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init_project(root, "Composition")
    track = add_track(root, 0, "Lead")["track"]["id"]
    import_lyrics_text(root, 1, track, "A line\nSecond line\n", source_name="lead.txt")
    phrases = snapshot(root)["lyrics"]["phrases"]
    assert [phrase["source_name"] for phrase in phrases] == ["lead.txt", "lead.txt"]
    retained = list((root / "sources" / "lyrics").glob("*.txt"))
    assert len(retained) == 1
    assert retained[0].read_text() == "A line\nSecond line\n"


def test_input_adapter_ignores_control_points(tmp_path: Path) -> None:
    source = tmp_path / "song.osu"
    source.write_text(
        """osu file format v14
[General]
AudioFilename: song.wav
[Metadata]
Title: Example
[TimingPoints]
-250,500,6,0,0,100,1,0
500,-50,4,0,0,100,0,0
1001,400,3,0,0,100,1,0
""",
        encoding="utf-8",
    )
    imported = read_beatmap(source)
    assert len(imported.tempo) == 2
    assert imported.tempo[0].to_dict()["denominator"] == 4
    assert imported.tempo[1].start_ms == 1001


def test_input_adapter_rejects_an_unbounded_timing_number(tmp_path: Path) -> None:
    source = tmp_path / "song.osu"
    source.write_text(
        """osu file format v14
[General]
AudioFilename: song.wav
[Metadata]
Title: Example
[TimingPoints]
0,1e10000000,4,2,1,60,1,0
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Invalid beat length"):
        read_beatmap(source)


def test_input_adapter_rejects_an_oversized_beatmap(tmp_path: Path) -> None:
    source = tmp_path / "song.osu"
    source.write_bytes(b"[TimingPoints]\n" + b"0,500,4,2,1,60,1,0\n" + b"\n" * (9 * 1024 * 1024))
    with pytest.raises(ValueError, match="exceeds"):
        read_beatmap(source)


def test_tempo_map_can_change_to_an_unusual_meter(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init_project(root, "Composition")
    put_tempo_map(
        root,
        0,
        [TempoChange(0, 500, 6, 8), TempoChange(3001, 400, 8, 12)],
        "Score switches to eight twelfth-note pulses",
    )
    project = snapshot(root)["project"]
    assert project["tempo_map"][1] == {
        "start_ms": "3001",
        "quarter_ms": "400",
        "numerator": 8,
        "denominator": 12,
    }
    assert project["tempo_policy"]["source"] == "manual"


def test_interrupted_two_file_save_rolls_forward_from_journal(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init_project(root, "Composition")
    project, lyrics = load_project(root)
    project["revision"] = lyrics["revision"] = 1
    project["name"] = "Recovered name"
    (root / ".transaction.json").write_text(json.dumps({"project": project, "lyrics": lyrics}))
    (root / "lyrics.json").write_text(json.dumps(lyrics))
    recovered = snapshot(root)
    assert recovered["project"]["name"] == "Recovered name"
    assert recovered["project"]["revision"] == 1
    assert not (root / ".transaction.json").exists()


def _digest(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def _capture_manifest(
    *,
    source: str = "timeline-v1",
    records: str = "records-v1",
    audio: str = "song-v1",
    audio_origin: str = "/projects/one/song.ogg",
    captures: tuple[str, ...] = ("capture-1",),
) -> dict[str, object]:
    """A capture holding one source file, the records, the media and the capture store."""
    return {
        "entries": [
            {"path": "scenes", "kind": "directory", "sha256": None, "bytes": 0},
            {"path": "scenes/timeline.py", "kind": "file", "sha256": _digest(source), "bytes": 12},
            {"path": "project.json", "kind": "file", "sha256": _digest(records), "bytes": 20},
            {"path": "assets/imported", "kind": "directory", "sha256": None, "bytes": 0},
            *[
                {
                    "path": f"assets/imported/{name}.png",
                    "kind": "file",
                    "sha256": _digest(name),
                    "bytes": 30,
                }
                for name in captures
            ],
        ],
        "external": [
            {
                "path": "media/audio_path.ogg",
                "kind": "file",
                "origin": audio_origin,
                "sha256": _digest(audio),
                "bytes": 40,
            }
        ],
        "media_mapping": {"audio_path": "media/audio_path.ogg"},
        "versions": {"compiler": "beatwright.captured_scene_v1"},
    }


def test_the_timeline_source_identity_ignores_records_captures_and_media_paths() -> None:
    roots = ("scenes", "data")
    published = timeline_source_sha256(_capture_manifest(), roots)
    assert published == timeline_source_sha256(
        _capture_manifest(
            records="records-v2",
            audio_origin="/elsewhere/song.ogg",
            captures=("capture-1", "capture-2"),
        ),
        roots,
    )


def test_a_changed_source_or_media_file_changes_the_timeline_source_identity() -> None:
    roots = ("scenes", "data")
    published = timeline_source_sha256(_capture_manifest(), roots)
    assert published != timeline_source_sha256(_capture_manifest(source="timeline-v2"), roots)
    assert published != timeline_source_sha256(_capture_manifest(audio="song-v2"), roots)
