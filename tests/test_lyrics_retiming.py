"""Retime an isolated passage without replacing neighboring or reviewed words."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from beatwright.lyrics.app import create_app
from beatwright.model import JsonObject
from beatwright.project import (
    import_timing_bytes,
    init_project,
    load_project,
    patch_word,
    relink_audio,
)
from beatwright.project.retiming import AlignPassage

pytestmark = pytest.mark.integration

AUDIO = {"language": "en", "audio_sha256": hashlib.sha256(b"song").hexdigest()}
PREVIEW = "/api/retime/preview"
APPLY = "/api/retime/apply"


def align(lines: list[str], start: int, end: int) -> JsonObject:
    count = sum(len(line.split()) for line in lines)
    step = (end - start) // count
    rows = []
    for line in lines:
        row = []
        for word in line.split():
            row.append(
                {
                    "text": word,
                    "onset_ms": start,
                    "release_ms": start + step,
                    "flags": ["timing_disagreement"],
                }
            )
            start += step
        rows.append(row)
    return {"schema_version": 1, "alignment": AUDIO, "phrases": rows}


def client(directory: Path, worker: AlignPassage | None = align) -> TestClient:
    return TestClient(
        create_app(directory, align=worker),
        base_url="http://127.0.0.1:8766",
        client=("127.0.0.1", 50000),
    )


@pytest.fixture
def passage(tmp_path: Path) -> tuple[Path, JsonObject]:
    directory = tmp_path / "song"
    init_project(directory, "Draft")
    audio = directory / "song.wav"
    audio.write_bytes(b"song")
    relink_audio(directory, 0, audio)
    data = align(["before", "two words", "after"], 0, 4000)
    receipt = import_timing_bytes(
        directory, 1, None, json.dumps(data).encode(), source_name="draft"
    )
    return directory, {
        "revision": 2,
        "phrase_ids": [receipt["phrase_ids"][1]],
        "text": "two new\nwords",
        "start_ms": 1000,
        "end_ms": 3000,
    }


def test_retiming_keeps_ids_and_undo_restores_whole_passage(
    passage: tuple[Path, JsonObject],
) -> None:
    directory, payload = passage
    prior = load_project(directory)[1]["phrases"]
    patch_word(directory, 2, prior[0]["words"][0]["id"], {"review_status": "reviewed"})
    patch_word(directory, 3, prior[1]["words"][0]["id"], {"lead_in_ms": 120})
    before = load_project(directory)
    with client(directory) as http:
        assert http.get("/api/lyrics-state").json()["project"]["retiming"]
        response = http.post(PREVIEW, json={**payload, "revision": 4})
        assert response.status_code == 200, response.text
        preview = response.json()
        assert len(preview["phrases"]) == 2
        assert load_project(directory) == before
        request = {"revision": 4, "draft": preview["draft"]}
        assert http.post(APPLY, json={**request, "draft": "other"}).status_code == 400
        saved = http.post(APPLY, json=request)
        assert saved.status_code == 200, saved.text
        changed = load_project(directory)[1]["phrases"]
        assert changed[0] == before[1]["phrases"][0]
        assert changed[-1] == prior[-1]
        assert changed[1]["words"][0]["id"] == prior[1]["words"][0]["id"]
        assert changed[2]["words"][0]["id"] == prior[1]["words"][1]["id"]
        assert changed[1]["words"][0]["lead_in_ms"] == 120
        assert changed[1]["words"][1]["review_status"] == "proposed"
        assert changed[1]["words"][1]["evidence"]["flags"] == ["timing_disagreement"]
        assert http.post(APPLY, json={"revision": 5, "draft": preview["draft"]}).status_code == 409
        assert http.post("/api/history/undo", json={"revision": 5}).status_code == 200
        assert load_project(directory)[1]["phrases"] == before[1]["phrases"]
        assert http.post("/api/history/redo", json={"revision": 6}).status_code == 200
        assert load_project(directory)[1]["phrases"] == changed


def test_preview_is_optional_and_scoped_to_one_session(passage: tuple[Path, JsonObject]) -> None:
    directory, payload = passage
    with client(directory, None) as http:
        assert http.post(PREVIEW, json=payload).status_code == 404
        assert http.post(APPLY, json=payload).status_code == 404
    with client(directory) as a, client(directory) as b:
        key = a.post(PREVIEW, json=payload).json()["draft"]
        assert b.post(APPLY, json={"revision": 2, "draft": key}).status_code == 400
        a.post(PREVIEW, json={**payload, "text": "two words"}).raise_for_status()
        assert a.post(APPLY, json={"revision": 2, "draft": key}).status_code == 400
    assert load_project(directory)[0]["revision"] == 2


@pytest.mark.parametrize(
    "change",
    [
        {"start_ms": 999},
        {"end_ms": 3001},
        {"start_ms": 3000},
        {"start_ms": True},
        {"end_ms": 80000},
        {"text": ""},
        {"text": "x " * 513},
        {"phrase_ids": ["unknown"]},
        {"phrase_ids": []},
        {"text": "x\n" * 65},
    ],
)
def test_invalid_range_never_runs_provider(
    passage: tuple[Path, JsonObject], change: JsonObject
) -> None:
    directory, payload = passage

    def fail(*_: object) -> JsonObject:
        pytest.fail("Unexpected model invocation")

    with client(directory, fail) as http:
        assert http.post(PREVIEW, json={**payload, **change}).status_code == 400
        ids = [p["id"] for p in load_project(directory)[1]["phrases"]]
        assert http.post(PREVIEW, json={**payload, "phrase_ids": ids[::2]}).status_code == 400


@pytest.mark.parametrize("change", ["recording", "text", "overlap", "flags", "bounds", "empty"])
def test_invalid_proposal_never_reaches_apply(
    passage: tuple[Path, JsonObject], change: str
) -> None:
    directory, payload = passage

    def corrupt(lines: list[str], start: int, end: int) -> JsonObject:
        result = align(lines, start, end)
        word = result["phrases"][0][0]
        match change:
            case "recording":
                result["alignment"] = {**AUDIO, "audio_sha256": "f" * 64}
            case "text":
                word["text"] = "replacement"
            case "overlap":
                word["release_ms"] = end
            case "flags":
                word["flags"] = ["unknown"]
            case "bounds":
                word["onset_ms"] = start - 1
            case "empty":
                result["phrases"] = []
        return result

    with client(directory, corrupt) as http:
        assert http.post(PREVIEW, json=payload).status_code == 400
        assert load_project(directory)[0]["revision"] == 2


def test_edited_passage_rejects_stale_and_reviewed_words(passage: tuple[Path, JsonObject]) -> None:
    directory, payload = passage
    with client(directory) as http:
        key = http.post(PREVIEW, json=payload).json()["draft"]
        word = load_project(directory)[1]["phrases"][1]["words"][0]
        patch_word(directory, 2, word["id"], {"text": "changed"})
        assert http.post(APPLY, json={"revision": 2, "draft": key}).status_code == 409
        assert http.post(PREVIEW, json=payload).status_code == 409
        refusal = http.post(PREVIEW, json={**payload, "revision": 3})
        assert refusal.status_code == 400 and "reviewed" in refusal.text
        assert load_project(directory)[1]["phrases"][1]["words"][0]["text"] == "changed"


def test_recheck_recording_before_apply(passage: tuple[Path, JsonObject]) -> None:
    directory, payload = passage
    with client(directory) as http:
        key = http.post(PREVIEW, json=payload).json()["draft"]
        (directory / "song.wav").write_bytes(b"different")
        assert http.post(APPLY, json={"revision": 2, "draft": key}).status_code == 400
        assert http.post(PREVIEW, json=payload).status_code == 400
        assert load_project(directory)[0]["revision"] == 2


def test_reviewed_cues_bound_each_search(passage: tuple[Path, JsonObject]) -> None:
    directory, _ = passage
    before = load_project(directory)[1]["phrases"]
    pinned = before[1]["words"][0]
    patch_word(
        directory, 2, pinned["id"], {"onset_ms": 1125, "release_ms": 1875, "lead_out_ms": 170}
    )
    saved = load_project(directory)[1]["phrases"]
    requests = []

    def record(lines: list[str], start: int, end: int) -> JsonObject:
        requests.append((lines, start, end))
        return align(lines, start, end)

    payload = {
        "revision": 3,
        "phrase_ids": [r["id"] for r in before],
        "text": "before\ntwo words\nafter",
        "start_ms": 0,
        "end_ms": 4000,
    }
    with client(directory, record) as http:
        preview = http.post(PREVIEW, json=payload)
        assert preview.status_code == 200, preview.text
        assert requests == [(["before"], 0, 1125), (["words", "after"], 1875, 4000)]
        response = http.post(APPLY, json={"revision": 3, "draft": preview.json()["draft"]})
        assert response.status_code == 200, response.text
        new = load_project(directory)[1]["phrases"]
        assert new[1]["words"][0] == saved[1]["words"][0]
        assert new[1]["words"][1]["onset_ms"] == 2000
        assert new[0]["words"][0]["release_ms"] == 1000
        assert http.post("/api/history/undo", json={"revision": 4}).status_code == 200
        assert load_project(directory)[1]["phrases"] == saved


def test_locked_cues_cannot_be_squeezed_or_silently_changed(
    passage: tuple[Path, JsonObject],
) -> None:
    directory, payload = passage
    selected = load_project(directory)[1]["phrases"][1]["words"]
    for offset, w in enumerate(selected):
        patch_word(directory, 2 + offset, w["id"], {"review_status": "reviewed"})
    with client(directory) as http:
        for start in (1000, 1001):
            response = http.post(
                PREVIEW, json={**payload, "revision": 4, "start_ms": start, "text": "two words"}
            )
            assert response.status_code == 400 and "reviewed" in response.text.lower()
    assert load_project(directory)[0]["revision"] == 4


def test_preview_uses_the_selected_grid_and_commits_exactly_once(
    passage: tuple[Path, JsonObject],
) -> None:
    directory, payload = passage
    before = load_project(directory)
    with client(directory) as http:
        # Three words fit in two beats on a triplet grid. Whole beats cannot
        # accommodate them without crossing one of the neighboring cues.
        request = {**payload, "end_ms": 2000}
        for bad in (True, 5, 1):
            response = http.post(PREVIEW, json={**request, "divisor": bad})
            assert response.status_code == 400
            assert load_project(directory) == before
        response = http.post(PREVIEW, json={**request, "divisor": 3})
        assert response.status_code == 200, response.text
        preview = response.json()
        cues = [w for line in preview["phrases"] for w in line]
        assert [(w["onset_ms"], w["release_ms"]) for w in cues] == [
            (1000, 1333),
            (1333, 1667),
            (1667, 2000),
        ]
        assert load_project(directory) == before
        applied = http.post(APPLY, json={"revision": 2, "draft": preview["draft"]})
        assert applied.status_code == 200
        saved = load_project(directory)[1]["phrases"][1:3]
        words = [
            {key: word[key] for key in ("text", "onset_ms", "release_ms")}
            for row in saved
            for word in row["words"]
        ]
        assert words == cues
        assert http.post("/api/history/undo", json={"revision": 3}).status_code == 200
        assert load_project(directory)[1] == {**before[1], "revision": 4}
