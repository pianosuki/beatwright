from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from beatwright.lyrics.app import create_app
from beatwright.project import (
    _write_json,
    add_track,
    import_lyrics_text,
    init_project,
    load_project,
    relink_audio,
    snapshot,
)

pytestmark = pytest.mark.integration


def project(tmp_path: Path) -> tuple[Path, str]:
    directory = tmp_path / "project"
    init_project(directory, "Lyrics")
    track = add_track(directory, 0, "Lead")["track"]["id"]
    import_lyrics_text(directory, 1, track, "one two\nthree four\n", source_name="browser import")
    return directory, track


def client(directory: Path) -> TestClient:
    return TestClient(
        create_app(directory),
        base_url="http://127.0.0.1:8766",
        client=("127.0.0.1", 50000),
    )


def words(directory: Path) -> list[dict[str, object]]:
    return [word for phrase in snapshot(directory)["lyrics"]["phrases"] for word in phrase["words"]]


def test_page_and_state_are_served_with_etag(tmp_path: Path) -> None:
    directory, track = project(tmp_path)
    with client(directory) as http:
        page = http.get("/")
        assert page.status_code == 200
        assert "lyrics.js" in page.text
        assert http.get("/lyrics/lyrics.js").status_code == 200
        assert http.get("/lyrics/lyrics.css").status_code == 200
        assert http.get("/lyrics/other.js").status_code == 404
        assert http.get("/preview/preview.js").status_code == 404

        response = http.get("/api/lyrics-state")
        assert response.status_code == 200
        state = response.json()
        assert state["project"]["name"] == "Lyrics"
        assert state["project"]["revision"] == 2
        assert state["project"]["tracks"] == [
            {
                "id": track,
                "name": "Lead",
                "color": "#77bfff",
                "role": "lead",
                "language": None,
                "visible": True,
            }
        ]
        assert state["project"]["media"] == {
            "audio": False,
            "background": False,
            "audio_key": None,
        }
        assert state["project"]["timeline"] is None
        assert state["project"]["recompile_command"].startswith("beatwright timeline compile ")
        assert str(directory) in state["project"]["recompile_command"]
        assert state["project"]["recompile_command"].endswith("--revision 2")
        assert "imported_assets" not in state["project"]
        assert "scene_build" not in state["project"]
        assert state["lyrics"]["phrases"][0]["split_mode"] == "whitespace"
        assert [word["text"] for word in state["lyrics"]["phrases"][0]["words"]] == ["one", "two"]
        assert state["history"] == {"undo_count": 2, "redo_count": 0, "limit": 50, "legacy": False}
        etag = response.headers["etag"]
        assert etag == '"rev-2-0-0"'
        assert http.get("/api/lyrics-state", headers={"If-None-Match": etag}).status_code == 304


def test_patch_word_uses_revision_and_returns_state(tmp_path: Path) -> None:
    directory, _ = project(tmp_path)
    word = words(directory)[0]
    with client(directory) as http:
        response = http.patch(
            f"/api/words/{word['id']}",
            json={"revision": 2, "changes": {"text": "ONE", "onset_ms": 100}},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["state"]["project"]["revision"] == 3
        changed = payload["state"]["lyrics"]["phrases"][0]["words"][0]
        assert changed["text"] == "ONE"
        assert changed["onset_ms"] == 100
        assert changed["review_status"] == "reviewed"
        assert response.headers["etag"] == '"rev-3-0-0"'

        stale = http.patch(
            f"/api/words/{word['id']}", json={"revision": 2, "changes": {"text": "X"}}
        )
        assert stale.status_code == 409
        assert stale.json() == {
            "code": "stale_revision",
            "message": "Expected revision 2, current revision 3",
            "revision": 3,
        }
        assert (
            http.patch(f"/api/words/{word['id']}", json={"changes": {"text": "X"}}).status_code
            == 400
        )
        assert (
            http.patch(
                f"/api/words/{word['id']}",
                json={"revision": 3, "changes": {"release_ms": 1}},
            ).status_code
            == 400
        )
        assert (
            http.patch(
                f"/api/words/{word['id']}",
                json={"revision": 3, "changes": {"colour": "red"}},
            ).status_code
            == 400
        )
        assert (
            http.patch(
                f"/api/words/{word['id']}",
                json={"revision": 3, "changes": {"text": " "}},
            ).status_code
            == 400
        )


def test_structural_operations_share_one_revision_each(tmp_path: Path) -> None:
    directory, _ = project(tmp_path)
    first = words(directory)[0]
    with client(directory) as http:
        added = http.post(
            "/api/words",
            json={
                "revision": 2,
                "phrase_id": snapshot(directory)["lyrics"]["phrases"][0]["id"],
                "text": "inserted",
                "onset_ms": 500,
                "release_ms": 700,
                "after_id": first["id"],
            },
        )
        assert added.status_code == 200
        inserted = added.json()["detail"]["word"]
        assert added.json()["state"]["project"]["revision"] == 3
        assert words(directory)[1]["text"] == "inserted"

        split = http.post(
            f"/api/words/{inserted['id']}/split",
            json={"revision": 3, "split_ms": 600, "first_text": "ins", "second_text": "erted"},
        )
        assert split.status_code == 200
        assert split.json()["state"]["project"]["revision"] == 4
        assert words(directory)[1]["text"] == "ins"
        assert words(directory)[2]["text"] == "erted"

        merged = http.post(
            "/api/words/merge",
            json={
                "revision": 4,
                "first_id": words(directory)[1]["id"],
                "second_id": words(directory)[2]["id"],
            },
        )
        assert merged.status_code == 200
        assert words(directory)[1]["text"] == "ins erted"

        moved = http.post(
            "/api/words/move",
            json={"revision": 5, "word_ids": [words(directory)[0]["id"]], "delta_ms": 250},
        )
        assert moved.status_code == 200
        assert words(directory)[0]["onset_ms"] == 250
        assert moved.json()["detail"]["delta_ms"] == 250

        removed = http.delete(f"/api/words/{words(directory)[0]['id']}", params={"revision": 6})
        assert removed.status_code == 200
        assert [word["text"] for word in words(directory)] == ["ins erted", "two", "three", "four"]
        assert http.delete(f"/api/words/{words(directory)[0]['id']}").status_code == 422


def test_character_import_records_the_mode(tmp_path: Path) -> None:
    directory, track = project(tmp_path)
    with client(directory) as http:
        response = http.post(
            "/api/import-lyrics",
            json={
                "revision": 2,
                "track_id": track,
                "text": "夜明け\n",
                "anchor_ms": 0,
                "split_mode": "character",
            },
        )
        assert response.status_code == 200
        phrases = response.json()["state"]["lyrics"]["phrases"]
        assert phrases[-1]["split_mode"] == "character"
        assert [word["text"] for word in phrases[-1]["words"]] == ["夜", "明", "け"]
        assert all(word["review_status"] == "proposed" for word in phrases[-1]["words"])
        assert (
            http.post(
                "/api/import-lyrics",
                json={
                    "revision": 3,
                    "track_id": track,
                    "text": "line\n",
                    "anchor_ms": 0,
                    "split_mode": "sentences",
                },
            ).status_code
            == 400
        )
        assert (
            http.post(
                "/api/import-lyrics",
                json={"revision": 3, "track_id": track, "text": "line\n", "anchor_ms": 0},
            ).status_code
            == 200
        )


def test_import_bounds_and_unknown_track(tmp_path: Path) -> None:
    directory, track = project(tmp_path)
    with client(directory) as http:
        assert (
            http.post(
                "/api/import-lyrics",
                json={"revision": 2, "track_id": "missing", "text": "line", "anchor_ms": 0},
            ).status_code
            == 400
        )
        assert (
            http.post(
                "/api/import-lyrics",
                json={"revision": 2, "track_id": track, "text": "  \n", "anchor_ms": 0},
            ).status_code
            == 400
        )
        oversized = "a " * (1024 * 1024)
        assert (
            http.post(
                "/api/import-lyrics",
                json={"revision": 2, "track_id": track, "text": oversized, "anchor_ms": 0},
            ).status_code
            == 400
        )
        assert (
            http.post(
                "/api/import-lyrics",
                json={"revision": 2, "track_id": track, "text": "line", "anchor_ms": 1.5},
            ).status_code
            == 400
        )


def test_track_visibility_and_metadata_are_independent(tmp_path: Path) -> None:
    directory, track = project(tmp_path)
    with client(directory) as http:
        response = http.patch(
            f"/api/tracks/{track}", json={"revision": 2, "changes": {"visible": False}}
        )
        assert response.status_code == 200
        assert response.json()["state"]["project"]["tracks"][0]["visible"] is False
        assert (
            http.patch(
                f"/api/tracks/{track}",
                json={
                    "revision": 3,
                    "changes": {"name": "Renamed", "role": "choir", "language": "ja"},
                },
            ).status_code
            == 200
        )
        assert (
            http.patch(
                f"/api/tracks/{track}",
                json={"revision": 4, "changes": {"visible": "no"}},
            ).status_code
            == 400
        )

        updated = load_project(directory)[0]["tracks"][0]
        assert (updated["name"], updated["visible"], updated["role"], updated["language"]) == (
            "Renamed",
            False,
            "choir",
            "ja",
        )
        for changes in ({"name": "  "}, {"id": "changed"}, {"role": "bad"}, {}):
            assert (
                http.patch(
                    f"/api/tracks/{track}", json={"revision": 4, "changes": changes}
                ).status_code
                == 400
            )


def test_manage_tracks_and_restore_deleted_cues(tmp_path: Path) -> None:
    directory, track = project(tmp_path)
    original = load_project(directory)
    with client(directory) as http:
        extra = http.post(
            "/api/tracks", json={"name": "Chorus", "role": "choir", "revision": 2}
        ).json()["detail"]["track"]
        path = "/api/tracks/" + extra["id"]
        assert http.post(path + "/move", json={"direction": "up", "revision": 3}).status_code == 200
        assert load_project(directory)[0]["tracks"][0] == extra
        assert http.request("DELETE", path, json={"revision": 4}).status_code == 200
        assert load_project(directory)[0]["tracks"] == original[0]["tracks"]
        path = "/api/tracks/" + track
        for bad in ({}, {"remove_phrases": "yes"}, {"remove_phrases": False}):
            assert http.request("DELETE", path, json={"revision": 5, **bad}).status_code == 400
        assert (
            http.request("DELETE", path, json={"revision": 4, "remove_phrases": True}).status_code
            == 409
        )
        assert load_project(directory)[1]["phrases"] == original[1]["phrases"]
        assert (
            http.request("DELETE", path, json={"revision": 5, "remove_phrases": True}).status_code
            == 200
        )
        gone = load_project(directory)
        assert gone[0]["tracks"] == gone[1]["phrases"] == []
        assert http.post("/api/history/undo", json={"revision": 6}).status_code == 200
        restored = load_project(directory)
        assert restored[0]["tracks"] == original[0]["tracks"]
        assert restored[1]["phrases"] == original[1]["phrases"]


def test_paste_creates_first_track_atomically(tmp_path: Path) -> None:
    directory = tmp_path / "song"
    init_project(directory, "Song")
    with client(directory) as http:
        payload = {"revision": 0, "track_id": None, "text": "word one", "anchor_ms": 0}
        assert http.post("/api/import-lyrics", json=payload).status_code == 200
        project_data, lyrics = load_project(directory)
        assert lyrics["phrases"][0]["track_id"] == project_data["tracks"][0]["id"]
        assert http.post("/api/history/undo", json={"revision": 1}).status_code == 200
        assert load_project(directory)[0]["tracks"] == []


def test_undo_and_redo_restore_text(tmp_path: Path) -> None:
    directory, _ = project(tmp_path)
    word = words(directory)[0]
    with client(directory) as http:
        assert (
            http.patch(
                f"/api/words/{word['id']}", json={"revision": 2, "changes": {"text": "ONE"}}
            ).status_code
            == 200
        )
        undone = http.post("/api/history/undo", json={"revision": 3})
        assert undone.status_code == 200
        assert words(directory)[0]["text"] == "one"
        assert undone.json()["detail"]["undone"] == "patch_word"
        redone = http.post("/api/history/redo", json={"revision": 4})
        assert redone.status_code == 200
        assert words(directory)[0]["text"] == "ONE"
        assert redone.json()["state"]["history"] == {
            "undo_count": 3,
            "redo_count": 0,
            "limit": 50,
            "legacy": False,
        }
        assert http.post("/api/history/undo", json={"revision": 9}).status_code == 409
        assert http.post("/api/history/redo", json={"revision": 5}).status_code == 400


def test_missing_media_is_reported_and_served_as_404(tmp_path: Path) -> None:
    directory, _ = project(tmp_path)
    with client(directory) as http:
        state = http.get("/api/lyrics-state").json()
        assert state["project"]["media"] == {
            "audio": False,
            "background": False,
            "audio_key": None,
        }
        assert http.get("/api/media/audio").status_code == 404
        assert http.get("/api/media/background").status_code == 404


def test_relative_media_paths_resolve_against_the_project(tmp_path: Path) -> None:
    directory, _ = project(tmp_path)
    (directory / "song.wav").write_bytes(b"RIFF")
    project_record, _ = load_project(directory)
    project_record["media"]["audio_path"] = "song.wav"
    _write_json(directory / "project.json", project_record)
    with client(directory) as http:
        state = http.get("/api/lyrics-state").json()
        assert state["project"]["media"]["audio"] is True
        assert state["project"]["media"]["background"] is False
        assert len(state["project"]["media"]["audio_key"]) == 64
        response = http.get("/api/media/audio")
        assert response.status_code == 200
        assert response.content == b"RIFF"


def test_snap_uses_the_project_clock(tmp_path: Path) -> None:
    directory, _ = project(tmp_path)
    with client(directory) as http:
        assert http.get("/api/snap", params={"time_ms": 260}).json() == {"time_ms": 250}
        assert http.get("/api/snap", params={"time_ms": 260, "mode": "forward"}).json() == {
            "time_ms": 500
        }
        assert http.get("/api/snap", params={"time_ms": 260, "mode": "backward"}).json() == {
            "time_ms": 250
        }
        assert http.get(
            "/api/snap", params={"time_ms": 260, "mode": "steps", "count": 2}
        ).json() == {"time_ms": 750}
        for divisor, expected in ((3, 167), (6, 83), (12, 42)):
            assert http.get(
                "/api/snap", params={"time_ms": 0, "mode": "forward", "divisor": divisor}
            ).json() == {"time_ms": expected}
            assert http.get(
                "/api/snap", params={"time_ms": expected, "divisor": divisor}
            ).json() == {"time_ms": expected}
        assert http.get("/api/snap", params={"time_ms": 260, "divisor": 5}).status_code == 400
        assert http.get("/api/snap", params={"time_ms": 86_400_001}).status_code == 422


def test_timeline_staleness_tracks_the_recorded_revision(tmp_path: Path) -> None:
    directory, _ = project(tmp_path)
    project_record, _ = load_project(directory)
    manifest = directory / "timeline" / "manifest.json"
    manifest.parent.mkdir()
    manifest.write_bytes(b"{}")
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    project_record["compiled_timeline"] = {
        "directory": "timeline",
        "sha256": digest,
        "revision": project_record["revision"],
    }
    _write_json(directory / "project.json", project_record)
    with client(directory) as http:
        timeline = http.get("/api/lyrics-state").json()["project"]["timeline"]
        assert timeline == {"sha256": digest, "revision": 2, "stale": False}
        tag = http.get("/api/lyrics-state").headers["etag"]
        manifest.unlink()
        changed = http.get("/api/lyrics-state", headers={"If-None-Match": tag})
        assert changed.status_code == 200
        assert changed.json()["project"]["timeline"]["stale"]
        manifest.write_bytes(b"{}")
        word = words(directory)[0]
        assert (
            http.patch(
                f"/api/words/{word['id']}", json={"revision": 2, "changes": {"text": "ONE"}}
            ).status_code
            == 200
        )
        timeline = http.get("/api/lyrics-state").json()["project"]["timeline"]
        assert timeline["stale"] is True

    project_record, _ = load_project(directory)
    project_record["compiled_timeline"] = {"directory": "timeline", "sha256": digest}
    _write_json(directory / "project.json", project_record)
    with client(directory) as http:
        timeline = http.get("/api/lyrics-state").json()["project"]["timeline"]
        assert timeline["stale"] is True


def test_state_reports_legacy_history_until_the_first_write(tmp_path: Path) -> None:
    directory, _ = project(tmp_path)
    project_record, _ = load_project(directory)
    project_record["history"]["undo"].append(
        {
            "kind": "legacy",
            "revision": 1,
            "before": {"project": {}, "lyrics": {}},
            "after": {"project": {}, "lyrics": {}},
        }
    )
    _write_json(directory / "project.json", project_record)
    with client(directory) as http:
        state = http.get("/api/lyrics-state").json()
        assert state["history"]["legacy"] is True
        word = state["lyrics"]["phrases"][0]["words"][0]
        response = http.patch(
            f"/api/words/{word['id']}", json={"revision": 2, "changes": {"text": "ONE"}}
        )
        assert response.status_code == 200
        assert response.json()["state"]["history"]["legacy"] is False


def test_page_assets_never_escape_their_allowlist(tmp_path: Path) -> None:
    directory, _ = project(tmp_path)
    with client(directory) as http:
        assert http.get("/lyrics/../project.json").status_code == 404
        assert http.get("/lyrics/%2e%2e%2fproject.json").status_code == 404
        assert http.get("/lyrics/lyrics.js/../../project.json").status_code == 404
        assert http.get("/api/media/..%2f..%2fproject.json").status_code == 404


def test_a_stale_write_succeeds_after_reloading_the_revision(tmp_path: Path) -> None:
    directory, _ = project(tmp_path)
    word = words(directory)[0]
    with client(directory) as http:
        assert (
            http.patch(
                f"/api/words/{word['id']}", json={"revision": 2, "changes": {"text": "ONE"}}
            ).status_code
            == 200
        )
        stale = http.patch(
            f"/api/words/{word['id']}", json={"revision": 2, "changes": {"text": "TWO"}}
        )
        assert stale.status_code == 409
        current = http.get("/api/lyrics-state").json()["project"]["revision"]
        retried = http.patch(
            f"/api/words/{word['id']}",
            json={"revision": current, "changes": {"text": "TWO"}},
        )
        assert retried.status_code == 200
        assert retried.json()["state"]["lyrics"]["phrases"][0]["words"][0]["text"] == "TWO"


def test_local_origin_is_required(tmp_path: Path) -> None:
    directory, _ = project(tmp_path)
    app = create_app(directory)
    remote = TestClient(app, base_url="http://127.0.0.1:8766", client=("10.0.0.5", 50000))
    with remote:
        assert remote.get("/").status_code == 403
    foreign = TestClient(app, base_url="http://127.0.0.1:8766", client=("127.0.0.1", 50000))
    with foreign:
        assert foreign.get("/", headers={"Origin": "http://127.0.0.1:9999"}).status_code == 403


def test_every_write_requires_the_current_revision(tmp_path: Path) -> None:
    directory, track = project(tmp_path)
    word = words(directory)[0]
    with client(directory) as http:
        for path, payload in [
            ("/api/words/move", {"word_ids": [word["id"]], "delta_ms": 1}),
            ("/api/words", {"phrase_id": "x", "text": "t", "onset_ms": 0, "release_ms": 1}),
            ("/api/words/merge", {"first_id": "a", "second_id": "b"}),
            ("/api/history/undo", {}),
            ("/api/history/redo", {}),
        ]:
            response = http.post(path, json=payload)
            assert response.status_code in {400, 404}, path
        assert (
            http.patch(f"/api/words/{word['id']}", json={"changes": {"text": "x"}}).status_code
            == 400
        )
        assert (
            http.patch(f"/api/tracks/{track}", json={"changes": {"visible": False}}).status_code
            == 400
        )
        assert (
            http.post(
                "/api/import-lyrics",
                json={"track_id": track, "text": "line", "anchor_ms": 0},
            ).status_code
            == 400
        )


def test_state_keeps_pending_reimport_visible(tmp_path: Path) -> None:
    directory, track = project(tmp_path)
    project_record, lyrics = load_project(directory)
    lyrics["reimport_pending"] = [
        {"track_id": track, "phrase_id": lyrics["phrases"][0]["id"], "reason": "changed"}
    ]
    project_record["revision"] += 1
    lyrics["revision"] = project_record["revision"]
    _write_json(directory / "project.json", project_record)
    _write_json(directory / "lyrics.json", lyrics)
    with client(directory) as http:
        pending = http.get("/api/lyrics-state").json()["lyrics"]["reimport_pending"]
        assert pending[0]["reason"] == "changed"


def test_editor_adds_the_first_track(tmp_path: Path) -> None:
    directory = tmp_path / "project"
    init_project(directory, "Lyrics")
    with client(directory) as http:
        assert http.get("/api/lyrics-state").json()["project"]["tracks"] == []
        response = http.post("/api/tracks", json={"revision": 0, "name": "Lyrics"})
        assert response.status_code == 200
        state = response.json()["state"]
        assert state["project"]["tracks"][0]["name"] == "Lyrics"
        assert state["project"]["revision"] == 1


def test_timeline_staleness_follows_the_content_not_the_revision(tmp_path: Path) -> None:
    from beatwright.project import timeline_inputs_sha256

    directory, track = project(tmp_path)
    project_record, lyrics = load_project(directory)
    manifest = directory / "timeline" / "manifest.json"
    manifest.parent.mkdir()
    manifest.write_bytes(b"{}")
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    project_record["compiled_timeline"] = {
        "directory": "timeline",
        "sha256": digest,
        "revision": project_record["revision"],
        "inputs_sha256": timeline_inputs_sha256(project_record, lyrics),
    }
    _write_json(directory / "project.json", project_record)
    revision = project_record["revision"]

    with client(directory) as http:

        def stale() -> bool:
            state = http.get("/api/lyrics-state").json()
            return state["project"]["timeline"]["stale"]

        assert stale() is False
        response = http.patch(
            f"/api/tracks/{track}",
            json={"revision": revision, "changes": {"visible": False}},
        )
        assert response.status_code == 200
        assert stale() is False
        response = http.patch(
            f"/api/tracks/{track}",
            json={"revision": revision + 1, "changes": {"visible": True}},
        )
        assert response.status_code == 200
        assert stale() is False

        word = words(directory)[0]
        original = {"onset_ms": word["onset_ms"], "release_ms": word["release_ms"]}
        moved = {
            "onset_ms": original["onset_ms"] + 100,
            "release_ms": original["release_ms"] + 100,
        }
        response = http.patch(
            f"/api/words/{word['id']}",
            json={"revision": revision + 2, "changes": moved},
        )
        assert response.status_code == 200
        assert stale() is True
        response = http.patch(
            f"/api/words/{word['id']}",
            json={"revision": revision + 3, "changes": original},
        )
        assert response.status_code == 200
        assert stale() is False

        response = http.patch(
            f"/api/words/{word['id']}",
            json={"revision": revision + 4, "changes": {"text": "ONE"}},
        )
        assert response.status_code == 200
        assert stale() is True


def timing_upload(revision: int) -> dict[str, object]:
    return {
        "track_id": None,
        "revision": revision,
        "text": json.dumps(
            {
                "schema_version": 1,
                "alignment": {
                    "language": "pt-BR",
                    "audio_sha256": hashlib.sha256(b"music").hexdigest(),
                },
                "phrases": [
                    [
                        {"text": "Mar", "onset_ms": 123, "release_ms": 490, "flags": []},
                        {
                            "text": "azul",
                            "onset_ms": 491,
                            "release_ms": 800,
                            "flags": ["timing_disagreement"],
                        },
                    ]
                ],
            }
        ),
    }


def test_alignment_import_creates_a_reviewable_track_in_one_edit(tmp_path: Path) -> None:
    directory, track = project(tmp_path)
    audio = directory / "recording.ogg"
    audio.write_bytes(b"music")
    relink_audio(directory, 2, audio)
    before = words(directory)
    with client(directory) as http:
        payload = timing_upload(3)
        route = "/api/import-timing"
        assert http.post(route, json={**payload, "track_id": track}).status_code == 400
        assert http.post(route, json={**payload, "revision": 2}).status_code == 409
        response = http.post(route, json=payload)
        assert response.status_code == 200, response.text
        state = response.json()["state"]
        assert state["project"]["revision"] == 4
        assert state["project"]["tracks"][-1]["language"] == "pt-BR"
        final = state["lyrics"]["phrases"][-1]["words"][-1]
        assert (final["onset_ms"], final["release_ms"]) == (500, 750)
        assert final["review_status"] == "proposed"
        assert final["review_flags"] == ["timing_disagreement"]
        assert "evidence" not in final
        assert words(directory)[: len(before)] == before
        assert http.post("/api/history/undo", json={"revision": 4}).status_code == 200
        assert words(directory) == before
        assert len(load_project(directory)[0]["tracks"]) == 1
        assert http.post("/api/history/redo", json={"revision": 5}).status_code == 200
        assert words(directory)[-1]["id"] == final["id"]
        assert (
            http.patch(
                f"/api/words/{final['id']}", json={"revision": 6, "changes": {"review_flags": []}}
            ).status_code
            == 400
        )


def test_editor_rejects_mismatched_or_external_alignment_audio(tmp_path: Path) -> None:
    directory = tmp_path / "new"
    audio = tmp_path / "outside.ogg"
    audio.write_bytes(b"music")
    init_project(directory, "Title", audio=audio)
    with client(directory) as http:

        def has_audio() -> bool:
            return http.get("/api/lyrics-state").json()["project"]["media"]["audio"]

        assert not has_audio()
        route = "/api/import-timing"
        result = http.post(route, json=timing_upload(0))
        assert result.status_code == 400 and "inside" in result.text
        local = directory / "song.ogg"
        local.write_bytes(b"other")
        relink_audio(directory, 0, local)
        assert has_audio()
        result = http.post(route, json=timing_upload(1))
        assert result.status_code == 400 and "different recording" in result.text
        local.write_bytes(b"music")
        local.rename(directory / "renamed.ogg")
        assert http.post(route, json=timing_upload(1)).status_code == 400
        assert load_project(directory)[0]["tracks"] == []


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("flags", ["made_up"]),
        ("flags", ["repeat_variation"] * 2),
        ("flags", [{}]),
        ("flags", "weak_onset"),
        ("onset_ms", 489),
        ("onset_ms", False),
        ("review_status", "reviewed"),
        ("evidence", {}),
    ],
)
def test_failed_alignment_import_does_not_add_a_track(
    tmp_path: Path, field: str, bad: object
) -> None:
    directory = tmp_path / "p"
    init_project(directory, "Title")
    audio = directory / "song.ogg"
    audio.write_bytes(b"music")
    relink_audio(directory, 0, audio)
    payload = timing_upload(1)
    doc = json.loads(str(payload["text"]))
    doc["phrases"][0][-1][field] = bad
    payload["text"] = json.dumps(doc)
    before = snapshot(directory)
    with client(directory) as http:
        assert http.post("/api/import-timing", json=payload).status_code == 400
    assert snapshot(directory) == before


def test_editor_timing_import_keeps_plain_json_compatible(tmp_path: Path) -> None:
    directory, track = project(tmp_path)
    body = {
        "schema_version": 1,
        "phrases": [[{"text": "朝", "onset_ms": 5107, "release_ms": 5212}]],
    }
    payload = {"revision": 2, "track_id": track, "text": json.dumps(body)}
    with client(directory) as http:
        route = "/api/import-timing"
        assert (
            http.post(
                route,
                json={**payload, "text": '{"schema_version":1,"schema_version":1,"phrases":[]}'},
            ).status_code
            == 400
        )
        assert http.post(route, json={**payload, "text": "歌" * 350000}).status_code == 400
        assert http.post(route, json=payload).status_code == 200
        last = words(directory)[-1]
        assert last["onset_ms"] == 5107
        assert last["evidence"] == {"method": "explicit_timing_import"}
        assert http.post(route, json={**payload, "revision": 3}).status_code == 400


def test_editor_refreshes_the_waveform_when_the_recording_changes(tmp_path: Path) -> None:
    directory, _ = project(tmp_path)
    song = directory / "song.wav"
    song.write_bytes(b"original")
    relink_audio(directory, 2, song)
    with client(directory) as http:
        first = http.get("/api/lyrics-state")
        headers = {"If-None-Match": first.headers["etag"]}
        assert http.get("/api/lyrics-state", headers=headers).status_code == 304
        song.write_bytes(b"new recording")
        fresh = http.get("/api/lyrics-state", headers=headers)
        assert fresh.status_code == 200
        assert (
            first.json()["project"]["media"]["audio_key"]
            != fresh.json()["project"]["media"]["audio_key"]
        )


def test_write_lines_and_cues_from_a_blank_project(tmp_path: Path) -> None:
    directory = tmp_path / "song"
    init_project(directory, "Song")
    with client(directory) as http:
        payload = {
            "revision": 0,
            "track_id": None,
            "text": "夜明",
            "split_mode": "character",
            "start_ms": 1080,
            "divisor": 2,
        }
        draft = http.post("/api/lines", json=payload)
        assert draft.status_code == 200, draft.text
        line = draft.json()["state"]["lyrics"]["phrases"][0]
        assert [(w["text"], w["onset_ms"], w["release_ms"]) for w in line["words"]] == [
            ("夜", 1000, 1250),
            ("明", 1250, 1500),
        ]
        track = line["track_id"]
        earlier = {**payload, "revision": 1, "text": "朝", "start_ms": 450, "track_id": track}
        before = http.post("/api/lines", json=earlier).json()["state"]
        assert before["lyrics"]["phrases"][0]["words"][0]["text"] == "朝"
        assert http.post("/api/lines", json={**earlier, "revision": 2}).status_code == 400
        assert http.post("/api/lines", json={**earlier, "start_ms": 2250}).status_code == 409
        insert = {
            "revision": 2,
            "word_id": line["words"][0]["id"],
            "position": "after",
            "text": "け",
            "divisor": 2,
        }
        for patch in (
            {},
            {"position": "start"},
            {"divisor": 9},
            {"position": "unknown"},
            {"text": "  "},
        ):
            assert http.post("/api/words/insert", json={**insert, **patch}).status_code == 400
        assert load_project(directory)[0]["revision"] == 2
        split = http.post(
            "/api/words/insert", json={**insert, "position": "end", "divisor": 4}
        ).json()["state"]
        changed = split["lyrics"]["phrases"][1]["words"]
        assert [(w["onset_ms"], w["release_ms"]) for w in changed] == [
            (1000, 1125),
            (1125, 1250),
            (1250, 1500),
        ]
        assert changed[-1] == line["words"][-1]
        assert (
            http.post("/api/history/undo", json={"revision": 3}).json()["state"]["lyrics"]
            == before["lyrics"]
        )
        extra = http.post(
            "/api/words/insert", json={**insert, "revision": 4, "position": "before"}
        ).json()["state"]
        assert extra["lyrics"]["phrases"][1]["words"][0]["onset_ms"] == 750
        deleted = http.post(
            "/api/words/remove",
            json={
                "revision": 5,
                "word_ids": [w["id"] for w in extra["lyrics"]["phrases"][1]["words"]],
            },
        ).json()["state"]
        assert deleted["lyrics"]["phrases"] == before["lyrics"]["phrases"][:1]
        assert (
            http.post("/api/history/undo", json={"revision": 6}).json()["state"]["lyrics"]
            == extra["lyrics"]
        )


def test_removing_last_cue_releases_the_track(tmp_path: Path) -> None:
    directory = tmp_path / "song"
    init_project(directory, "Song")
    with client(directory) as http:
        line = http.post(
            "/api/lines",
            json={
                "revision": 0,
                "track_id": None,
                "text": "One",
                "split_mode": "whitespace",
                "start_ms": 500,
            },
        ).json()["state"]["lyrics"]["phrases"][0]
        word = line["words"][0]["id"]
        state = http.delete(f"/api/words/{word}", params={"revision": 1}).json()["state"]
        assert state["lyrics"]["phrases"] == []
        assert state["project"]["tracks"][0]["id"] == line["track_id"]


def test_merge_selection_preserves_outer_timing_and_undo(tmp_path: Path) -> None:
    directory = tmp_path / "song"
    init_project(directory, "Lyrics")
    track = add_track(directory, 0, "Lead")["track"]["id"]
    import_lyrics_text(directory, 1, track, "夜明けの\n空", split_mode="character")
    original = words(directory)
    ids = [w["id"] for w in original]
    with client(directory) as http:
        for selection in (ids[:1], ids[:1] * 2, ids[:3:2], ids[1::-1], ids[3:]):
            result = http.post("/api/words/merge", json={"revision": 2, "word_ids": selection})
            assert result.status_code == 400
        assert words(directory) == original
        merged = http.post("/api/words/merge", json={"revision": 2, "word_ids": ids[:3]})
        assert merged.status_code == 200
        first, *rest = words(directory)
        assert first["id"] == ids[0]
        assert first["text"] == "夜明け"
        assert first["onset_ms"] == original[0]["onset_ms"]
        assert first["release_ms"] == original[2]["release_ms"]
        assert rest == original[3:]
        assert http.post("/api/history/undo", json={"revision": 3}).status_code == 200
        assert words(directory) == original


def test_move_track_by_index_is_one_edit(tmp_path: Path) -> None:
    directory, _ = project(tmp_path)
    add_track(directory, 2, "Choir")
    last = add_track(directory, 3, "Harmony")["track"]
    path = f"/api/tracks/{last['id']}/move"
    original = load_project(directory)[0]["tracks"]
    with client(directory) as http:
        for invalid in (
            {"index": -1},
            {"index": True},
            {"index": 3},
            {"index": 2},
            {"index": 0, "direction": "up"},
        ):
            assert http.post(path, json={"revision": 4, **invalid}).status_code == 400
        assert http.post(path, json={"revision": 4, "index": 0}).status_code == 200
        assert load_project(directory)[0]["tracks"] == [last, *original[:2]]
        assert http.post(path, json={"revision": 4, "index": 1}).status_code == 409
        assert http.post("/api/history/undo", json={"revision": 5}).status_code == 200
        assert load_project(directory)[0]["tracks"] == original
