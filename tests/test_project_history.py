"""Record-level history patches round-trip and stay small."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from beatwright.model import JsonObject
from beatwright.project import (
    ConflictError,
    add_track,
    import_lyrics_text,
    init_project,
    load_project,
    patch_word,
    snapshot,
    undo,
)
from beatwright.project import history as history_module
from beatwright.project.history import (
    HISTORY_VERSION,
    apply_state_diff,
    diff_state,
    normalize_history,
    state_sha256,
    trim_history,
)


def _write(directory: Path, project: JsonObject, lyrics: JsonObject) -> None:
    for name, value in (("project.json", project), ("lyrics.json", lyrics)):
        (directory / name).write_text(
            json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
        )


def _project(tmp_path: Path) -> tuple[Path, JsonObject, JsonObject]:
    directory = tmp_path / "project"
    init_project(directory, "History")
    track = add_track(directory, 0, "Lead")["track"]
    import_lyrics_text(directory, 1, str(track["id"]), "one two\nthree four\n")
    project, lyrics = load_project(directory)
    return directory, project, lyrics


def test_diff_round_trips_lists_dicts_and_scalars() -> None:
    before_project: JsonObject = {
        "name": "one",
        "tracks": [{"id": "a", "v": 1}, {"id": "b", "v": 2}],
        "imported_assets": {"x": {"id": "x", "v": 1}},
    }
    after_project: JsonObject = {
        "name": "two",
        "tracks": [{"id": "b", "v": 3}, {"id": "c", "v": 4}],
        "imported_assets": {"y": {"id": "y", "v": 2}},
    }
    before_lyrics: JsonObject = {"phrases": [{"id": "p", "words": [{"id": "w", "text": "a"}]}]}
    after_lyrics: JsonObject = {
        "phrases": [
            {"id": "p", "words": [{"id": "w", "text": "b"}]},
            {"id": "q", "words": []},
        ]
    }
    forward = diff_state(before_project, before_lyrics, after_project, after_lyrics)
    inverse = diff_state(after_project, after_lyrics, before_project, before_lyrics)
    project, lyrics = deepcopy(before_project), deepcopy(before_lyrics)
    apply_state_diff(project, lyrics, forward)
    assert project == after_project
    assert lyrics == after_lyrics
    apply_state_diff(project, lyrics, inverse)
    assert project == before_project
    assert lyrics == before_lyrics


def test_diff_ignores_history_and_revision() -> None:
    before: JsonObject = {
        "revision": 1,
        "history": {"undo": [], "redo": []},
        "name": "same",
    }
    after: JsonObject = {
        "revision": 2,
        "history": {"undo": [{"kind": "x"}], "redo": []},
        "name": "same",
    }
    assert diff_state(before, {}, after, {}) == {"version": HISTORY_VERSION}
    assert state_sha256(before, {}) == state_sha256(after, {})


def test_normalize_legacy_full_state_entry() -> None:
    before_project: JsonObject = {"revision": 1, "name": "a"}
    after_project: JsonObject = {"revision": 2, "name": "b"}
    entry: JsonObject = {
        "kind": "edit",
        "revision": 2,
        "before": {"project": before_project, "lyrics": {}},
        "after": {"project": after_project, "lyrics": {}},
    }
    history: JsonObject = {"undo": [entry], "redo": []}
    assert normalize_history(history)
    assert entry["before"]["version"] == HISTORY_VERSION
    assert entry["after"]["version"] == HISTORY_VERSION
    assert entry["before_sha256"] == state_sha256(before_project, {})
    assert entry["after_sha256"] == state_sha256(after_project, {})


def test_trim_history_by_count_and_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(history_module, "HISTORY_BUDGET_BYTES", 1_000)
    history: JsonObject = {
        "undo": [
            {
                "kind": "edit",
                "revision": index,
                "before": {"version": HISTORY_VERSION},
                "after": {"version": HISTORY_VERSION},
                "padding": "x" * 400,
            }
            for index in range(100)
        ],
        "redo": [],
    }
    dropped = trim_history(history)
    assert 1 <= len(history["undo"]) <= 3
    assert sum(history_module.entry_bytes(entry) for entry in history["undo"]) <= 1_000
    assert dropped == 100 - len(history["undo"])


def test_a_write_that_drops_history_says_so(tmp_path: Path) -> None:
    directory, project, _ = _project(tmp_path)
    for index in range(history_module.HISTORY_LIMIT + 2):
        project, lyrics = load_project(directory)
        word = lyrics["phrases"][0]["words"][0]
        receipt = patch_word(directory, project["revision"], word["id"], {"text": f"Word {index}"})
    assert receipt["history_dropped"] == 1
    assert snapshot(directory)["history"]["limit"] == history_module.HISTORY_LIMIT


def test_apply_rejects_a_missing_record() -> None:
    project: JsonObject = {"tracks": [{"id": "a"}]}
    lyrics: JsonObject = {}
    patch: JsonObject = {
        "version": HISTORY_VERSION,
        "project": {"records": {"tracks": {"remove": ["missing"]}}},
    }
    with pytest.raises(ValueError, match="missing record"):
        apply_state_diff(project, lyrics, patch)


def test_word_edit_records_a_small_diff_and_undoes(tmp_path: Path) -> None:
    directory, _, _ = _project(tmp_path)
    project, lyrics = load_project(directory)
    word = lyrics["phrases"][0]["words"][0]
    revision = project["revision"]
    patch_word(directory, revision, word["id"], {"text": "One"})
    saved = json.loads((directory / "project.json").read_text(encoding="utf-8"))
    entry = saved["history"]["undo"][-1]
    assert entry["before"]["version"] == HISTORY_VERSION
    assert entry["after"]["version"] == HISTORY_VERSION
    assert "project" not in entry["before"]
    assert len(json.dumps(entry, separators=(",", ":"))) < 10_000
    assert (directory / "project.json").stat().st_size < 100_000
    undo(directory, revision + 1)
    assert snapshot(directory)["lyrics"]["phrases"][0]["words"][0]["text"] == "one"


def test_undo_refuses_a_state_that_does_not_match_the_entry(tmp_path: Path) -> None:
    directory, _, _ = _project(tmp_path)
    project, lyrics = load_project(directory)
    word = lyrics["phrases"][0]["words"][0]
    patch_word(directory, project["revision"], word["id"], {"text": "One"})
    project, lyrics = load_project(directory)
    project["name"] = "Changed outside history"
    _write(directory, project, lyrics)
    with pytest.raises(ConflictError, match="does not match"):
        undo(directory, project["revision"])


def test_first_write_normalizes_a_legacy_history(tmp_path: Path) -> None:
    directory, project, lyrics = _project(tmp_path)
    current = project["revision"]
    state = {"project": deepcopy(project), "lyrics": deepcopy(lyrics)}
    state["project"].pop("history", None)
    legacy: JsonObject = {
        "kind": "legacy",
        "revision": current,
        "before": deepcopy(state),
        "after": deepcopy(state),
    }
    project["history"] = {"undo": [legacy], "redo": []}
    _write(directory, project, lyrics)
    loaded, _ = load_project(directory)
    word = loaded["history"]["undo"][0]
    assert "project" in word["before"]
    patch_word(directory, current, lyrics["phrases"][0]["words"][0]["id"], {"text": "One"})
    saved = json.loads((directory / "project.json").read_text(encoding="utf-8"))
    normalized = saved["history"]["undo"][0]
    assert normalized["before"]["version"] == HISTORY_VERSION
    assert "project" not in normalized["before"]
    assert normalized["before_sha256"]


def test_history_distinguishes_integer_and_float_configuration(tmp_path: Path) -> None:
    from beatwright.compiler.config import configure_scenes
    from beatwright.project import redo

    init_project(tmp_path, "Timeout", scaffold=True)
    configure_scenes(tmp_path, 0, ["scenes.main"])
    configure_scenes(tmp_path, 1, ["scenes.main"], timeout_seconds=6.0)
    undo(tmp_path, 2)
    undo(tmp_path, 3)
    redo(tmp_path, 4)
    redo(tmp_path, 5)
    assert type(load_project(tmp_path)[0]["scene_build"]["timeout_seconds"]) is float
