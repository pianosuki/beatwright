"""Shared cue operations, durable history and conservative source reimport."""

from __future__ import annotations

from pathlib import Path

import pytest

from beatwright.project import (
    ConflictError,
    add_track,
    add_word,
    import_lyrics_text,
    init_project,
    merge_words,
    move_words,
    patch_word,
    redo,
    reimport_lyrics_text,
    remove_word,
    remove_words,
    resolve_reimport,
    snapshot,
    split_word,
    undo,
)


def _project(tmp_path: Path) -> tuple[Path, str]:
    directory = tmp_path / "project"
    init_project(directory, "Cue test")
    track_id = add_track(directory, 0, "Lead")["track"]["id"]
    import_lyrics_text(directory, 1, track_id, "blue sky\nquiet sea\n", source_name="lead.txt")
    return directory, track_id


def test_cue_operations_preserve_continuation_ids_and_history_survives_reload(
    tmp_path: Path,
) -> None:
    directory, _ = _project(tmp_path)
    phrase = snapshot(directory)["lyrics"]["phrases"][0]
    first = phrase["words"][0]
    split = split_word(directory, 2, first["id"], 125, "blue", "light")
    assert split["first_id"] == first["id"]
    assert split["second_id"] != first["id"]
    merged = merge_words(directory, 3, first["id"], split["second_id"])
    assert merged["word_id"] == first["id"]
    assert snapshot(directory)["lyrics"]["phrases"][0]["words"][0]["text"] == "blue light"
    undo(directory, 4)
    assert len(snapshot(directory)["lyrics"]["phrases"][0]["words"]) == 3
    redo(directory, 5)
    assert len(snapshot(directory)["lyrics"]["phrases"][0]["words"]) == 2
    assert snapshot(directory)["history"]["undo_count"] > 0
    with pytest.raises(ConflictError):
        remove_word(directory, 5, first["id"])
    added = add_word(directory, 6, phrase["id"], "again", 1000, 1250)
    remove_word(directory, 7, added["word"]["id"])
    undo(directory, 8)
    assert any(
        w["id"] == added["word"]["id"] for w in snapshot(directory)["lyrics"]["phrases"][0]["words"]
    )


def test_reimport_retains_reviewed_word_and_flags_ambiguous_change(tmp_path: Path) -> None:
    directory, track_id = _project(tmp_path)
    original = snapshot(directory)["lyrics"]["phrases"]
    first = original[0]["words"][0]
    patch_word(directory, 2, first["id"], {"text": "Blue", "release_ms": 300})
    result = reimport_lyrics_text(directory, 3, track_id, "blue sky\nquiet ocean\n", "lead.txt")
    assert not result["pending"]
    after = snapshot(directory)["lyrics"]["phrases"]
    assert after[0]["id"] == original[0]["id"]
    assert after[0]["words"][0]["id"] == first["id"]
    assert after[0]["words"][0]["text"] == "Blue"
    assert after[0]["words"][0]["release_ms"] == 300
    assert after[1]["words"][0]["id"] == original[1]["words"][0]["id"]
    reviewed = after[0]["words"][0]
    result = reimport_lyrics_text(directory, 4, track_id, "azure sky\nquiet ocean\n", "lead.txt")
    assert len(result["pending"]) == 1
    assert snapshot(directory)["lyrics"]["phrases"][0]["words"][0] == reviewed


def test_reimport_review_can_keep_or_apply_changed_text(tmp_path: Path) -> None:
    directory, track_id = _project(tmp_path)
    first = snapshot(directory)["lyrics"]["phrases"][0]["words"][0]
    patch_word(directory, 2, first["id"], {"text": "Blue", "release_ms": 300})
    reimport_lyrics_text(directory, 3, track_id, "azure sky\nquiet sea\n", "lead.txt")
    keep = resolve_reimport(directory, 4, snapshot(directory)["lyrics"]["phrases"][0]["id"], "keep")
    assert keep["revision"] == 5
    state = snapshot(directory)
    assert state["lyrics"]["phrases"][0]["words"][0]["text"] == "Blue"
    assert not state["lyrics"]["reimport_pending"]
    repeated = reimport_lyrics_text(directory, 5, track_id, "azure sky\nquiet sea\n", "lead.txt")
    assert not repeated["pending"]
    assert snapshot(directory)["lyrics"]["phrases"][0]["words"][0]["text"] == "Blue"
    reimport_lyrics_text(directory, 6, track_id, "azure gold sky\nquiet sea\n", "lead.txt")
    phrase = snapshot(directory)["lyrics"]["phrases"][0]
    assert len(snapshot(directory)["lyrics"]["reimport_pending"]) == 1
    resolve_reimport(directory, 7, phrase["id"], "apply")
    state = snapshot(directory)
    words = state["lyrics"]["phrases"][0]["words"]
    assert [word["text"] for word in words] == ["azure", "gold", "sky"]
    assert words[-1]["id"] == phrase["words"][-1]["id"]
    assert all(word["review_status"] == "proposed" for word in words[:2])
    assert not state["lyrics"]["reimport_pending"]


def test_resolve_reimport_applies_character_mode_tokens(tmp_path: Path) -> None:
    directory = tmp_path / "project"
    init_project(directory, "Japanese cues")
    track_id = add_track(directory, 0, "歌詞", language="ja")["track"]["id"]
    import_lyrics_text(
        directory, 1, track_id, "夜明け\n", source_name="song.txt", split_mode="character"
    )
    reviewed = snapshot(directory)["lyrics"]["phrases"][0]["words"][1]
    patch_word(directory, 2, reviewed["id"], {"review_status": "reviewed"})
    reimport_lyrics_text(directory, 3, track_id, "夜更けだ\n", "song.txt")
    phrase = snapshot(directory)["lyrics"]["phrases"][0]
    assert len(snapshot(directory)["lyrics"]["reimport_pending"]) == 1
    resolve_reimport(directory, 4, phrase["id"], "apply")
    words = snapshot(directory)["lyrics"]["phrases"][0]["words"]
    assert [word["text"] for word in words] == ["夜", "更", "け", "だ"]


def test_reimport_review_can_explicitly_remove_absent_reviewed_phrase(tmp_path: Path) -> None:
    directory, track_id = _project(tmp_path)
    first = snapshot(directory)["lyrics"]["phrases"][0]
    patch_word(directory, 2, first["words"][0]["id"], {"text": "Blue"})
    reimport_lyrics_text(directory, 3, track_id, "quiet sea\n", "lead.txt")
    pending = snapshot(directory)["lyrics"]["reimport_pending"]
    assert len(pending) == 1 and pending[0]["candidate_text"] == ""
    resolve_reimport(directory, 4, first["id"], "apply")
    assert first["id"] not in {phrase["id"] for phrase in snapshot(directory)["lyrics"]["phrases"]}
    with pytest.raises(ValueError, match="No pending"):
        resolve_reimport(directory, 5, first["id"], "apply")


def test_batch_remove_words_is_one_revision_and_one_undo(tmp_path: Path) -> None:
    directory, _ = _project(tmp_path)
    before = snapshot(directory)
    phrase = before["lyrics"]["phrases"][0]
    ids = [word["id"] for word in phrase["words"]]
    result = remove_words(directory, 2, ids)
    assert result["revision"] == 3
    assert result["word_ids"] == ids
    after = snapshot(directory)
    assert after["lyrics"]["phrases"][0]["words"] == []
    assert after["lyrics"]["phrases"][1]["words"] == before["lyrics"]["phrases"][1]["words"]
    undo(directory, 3)
    assert snapshot(directory)["lyrics"]["phrases"][0]["words"] == phrase["words"]


def test_group_move_is_atomic_preserves_spacing_and_undoes_together(tmp_path: Path) -> None:
    directory, _ = _project(tmp_path)
    before = snapshot(directory)
    first, second = before["lyrics"]["phrases"][0]["words"]
    result = move_words(directory, 2, [first["id"], second["id"]], 375)
    assert result["revision"] == 3
    moved = snapshot(directory)["lyrics"]["phrases"][0]["words"]
    assert [w["onset_ms"] for w in moved] == [first["onset_ms"] + 375, second["onset_ms"] + 375]
    assert [w["release_ms"] - w["onset_ms"] for w in moved] == [
        first["release_ms"] - first["onset_ms"],
        second["release_ms"] - second["onset_ms"],
    ]
    undo(directory, 3)
    assert snapshot(directory)["lyrics"]["phrases"][0]["words"] == [first, second]
    with pytest.raises(ValueError, match="Unknown word"):
        move_words(directory, 4, [first["id"], "missing"], 100)


def test_reimport_preserves_other_sources_pending_on_the_same_track(tmp_path: Path) -> None:
    directory, track = _project(tmp_path)
    import_lyrics_text(directory, 2, track, "soft rain", 12000, "second.txt")
    phrases = snapshot(directory)["lyrics"]["phrases"]
    for revision, phrase in enumerate([phrases[0], phrases[-1]], 3):
        patch_word(directory, revision, phrase["words"][0]["id"], {"review_status": "reviewed"})
    a = reimport_lyrics_text(directory, 5, track, "azure sky\nquiet ocean\n", "lead.txt")
    b = reimport_lyrics_text(directory, 6, track, "light rain", "second.txt")
    assert len(a["pending"]) == len(b["pending"]) == 1
    assert snapshot(directory)["lyrics"]["reimport_pending"] == a["pending"] + b["pending"]
    resolve_reimport(directory, 7, phrases[0]["id"], "keep")
    assert snapshot(directory)["lyrics"]["reimport_pending"] == b["pending"]
