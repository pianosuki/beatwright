"""Linked occurrences keep stable cues and explicit local overrides."""

from __future__ import annotations

from pathlib import Path

import pytest

from beatwright.model import JsonObject
from beatwright.project import (
    ConflictError,
    add_track,
    add_word,
    import_lyrics_text,
    init_project,
    link_repeat,
    move_words,
    patch_word,
    propagate_repeat,
    put_tempo_map,
    reimport_lyrics_text,
    revert_repeat_word,
    snapshot,
    undo,
    unlink_repeat,
)
from beatwright.project.clock import TempoChange


def _project(tmp_path: Path) -> tuple[Path, list[JsonObject]]:
    root = tmp_path / "project"
    init_project(root, "Repeats", tempo=[TempoChange(0, 500), TempoChange(1000, 250)])
    track = add_track(root, 0, "Lead")["track"]["id"]
    import_lyrics_text(root, 1, track, "blue sky\nblue sky\n", source_name="lead.txt")
    return root, snapshot(root)["lyrics"]["phrases"]


def test_repeat_inherits_beat_pattern_with_stable_word_ids(tmp_path: Path) -> None:
    root, (source, target) = _project(tmp_path)
    ids = [word["id"] for word in target["words"]]
    link_repeat(root, 2, source["id"], target["id"])
    patch_word(root, 3, source["words"][1]["id"], {"onset_ms": 625, "release_ms": 875})
    repeated = snapshot(root)["lyrics"]["phrases"][1]
    assert [word["id"] for word in repeated["words"]] == ids
    assert (repeated["words"][1]["onset_ms"], repeated["words"][1]["release_ms"]) == (
        1563,
        1688,
    )
    assert repeated["repeat_link"]["overrides"] == {}
    with pytest.raises(ValueError, match="Unlink repeated phrases"):
        add_word(root, 4, source["id"], "again", 900, 950)
    assert snapshot(root)["project"]["revision"] == 4


def test_reviewed_repeat_override_survives_source_edits_and_can_revert(tmp_path: Path) -> None:
    root, (source, target) = _project(tmp_path)
    first_target = target["words"][0]
    patch_word(root, 2, first_target["id"], {"release_ms": 1450})
    link_repeat(root, 3, source["id"], target["id"])
    patch_word(root, 4, source["words"][0]["id"], {"release_ms": 300})
    repeated = snapshot(root)["lyrics"]["phrases"][1]
    assert repeated["words"][0]["release_ms"] == 1450
    assert repeated["repeat_link"]["overrides"][first_target["id"]]
    revert_repeat_word(root, 5, target["id"], first_target["id"])
    repeated = snapshot(root)["lyrics"]["phrases"][1]
    assert repeated["words"][0]["release_ms"] == 1400
    assert repeated["words"][0]["review_status"] == "proposed"
    patch_word(root, 6, first_target["id"], {"release_ms": 1475})
    propagate_repeat(root, 7, target["id"])
    assert snapshot(root)["lyrics"]["phrases"][1]["words"][0]["release_ms"] == 1400
    assert snapshot(root)["lyrics"]["phrases"][1]["words"][0]["review_status"] == "proposed"
    unlink_repeat(root, 8, target["id"])
    patch_word(root, 9, source["words"][0]["id"], {"release_ms": 350})
    assert snapshot(root)["lyrics"]["phrases"][1]["words"][0]["release_ms"] == 1400
    undo(root, 10)
    assert snapshot(root)["lyrics"]["phrases"][0]["words"][0]["release_ms"] == 300


def test_reviewing_linked_word_protects_it_from_later_source_changes(tmp_path: Path) -> None:
    root, (source, target) = _project(tmp_path)
    link_repeat(root, 2, source["id"], target["id"])
    target_second = target["words"][1]
    patch_word(root, 3, target_second["id"], {"onset_ms": 1550})
    patch_word(root, 4, source["words"][1]["id"], {"release_ms": 850, "text": "stars"})
    repeated = snapshot(root)["lyrics"]["phrases"][1]
    assert (
        repeated["words"][1]["text"],
        repeated["words"][1]["onset_ms"],
        repeated["words"][1]["release_ms"],
    ) == ("sky", 1550, 1625)
    assert set(repeated["repeat_link"]["overrides"][target_second["id"]])


def test_moving_whole_repeat_changes_anchor_without_reviewing_proposed_words(
    tmp_path: Path,
) -> None:
    root, (source, target) = _project(tmp_path)
    link_repeat(root, 2, source["id"], target["id"])
    move_words(root, 3, [word["id"] for word in target["words"]], 500)
    repeated = snapshot(root)["lyrics"]["phrases"][1]
    assert repeated["repeat_link"]["anchor_ms"] == 1750
    assert all(word["review_status"] == "proposed" for word in repeated["words"])
    patch_word(root, 4, source["words"][1]["id"], {"onset_ms": 625, "release_ms": 875})
    assert snapshot(root)["lyrics"]["phrases"][1]["words"][1]["onset_ms"] == 2000 + 63


def test_repeat_placement_and_tempo_change_follow_written_beats(tmp_path: Path) -> None:
    root, (source, target) = _project(tmp_path)
    link_repeat(root, 2, source["id"], target["id"])
    move_words(root, 3, [word["id"] for word in target["words"]], 500)
    moved = snapshot(root)["lyrics"]["phrases"][1]
    assert moved["repeat_link"]["anchor_ms"] == 1750
    assert [word["onset_ms"] for word in moved["words"]] == [1750, 2000]
    put_tempo_map(root, 4, [TempoChange(0, 500), TempoChange(1000, 200)], "Faster repeat")
    changed = snapshot(root)["lyrics"]["phrases"][1]
    assert [word["onset_ms"] for word in changed["words"]] == [1750, 1950]
    with pytest.raises(ConflictError):
        unlink_repeat(root, 4, target["id"])


def test_reimport_change_to_linked_source_propagates_without_replacing_word_ids(
    tmp_path: Path,
) -> None:
    root, (source, target) = _project(tmp_path)
    target_ids = [word["id"] for word in target["words"]]
    link_repeat(root, 2, source["id"], target["id"])
    result = reimport_lyrics_text(root, 3, source["track_id"], "blue cloud\nblue sky\n", "lead.txt")
    assert any(item["phrase_id"] == target["id"] for item in result["pending"])
    repeated = snapshot(root)["lyrics"]["phrases"][1]
    assert [word["id"] for word in repeated["words"]] == target_ids
    assert [word["text"] for word in repeated["words"]] == ["blue", "cloud"]
    assert repeated["repeat_link"]["overrides"] == {}


def test_reimport_change_to_linked_target_becomes_local_word_override(tmp_path: Path) -> None:
    root, (source, target) = _project(tmp_path)
    link_repeat(root, 2, source["id"], target["id"])
    reimport_lyrics_text(root, 3, source["track_id"], "blue sky\nblue cloud\n", "lead.txt")
    patch_word(root, 4, source["words"][1]["id"], {"text": "stars"})
    repeated = snapshot(root)["lyrics"]["phrases"][1]
    assert repeated["words"][1]["text"] == "cloud"
    assert "text" in repeated["repeat_link"]["overrides"][target["words"][1]["id"]]


def test_manual_cue_insertion_preserves_linked_lines(tmp_path: Path) -> None:
    from beatwright.project import insert_cue

    root, (source, target) = _project(tmp_path)
    link_repeat(root, 2, source["id"], target["id"])
    for line in (source, target):
        with pytest.raises(ValueError, match="Unlink"):
            insert_cue(root, 3, line["words"][0]["id"], "extra", "end", divisor=8)
    assert snapshot(root)["project"]["revision"] == 3
