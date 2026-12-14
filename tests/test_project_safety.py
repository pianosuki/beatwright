"""Project files cannot redirect a read or a write outside the project."""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from beatwright.compiler.inputs import operator_config
from beatwright.compiler.registry import _worker_limits
from beatwright.lyrics.app import create_app as lyrics_app
from beatwright.lyrics.state import media_file
from beatwright.preview.app import create_app as preview_app
from beatwright.project import add_track, init_project, load_project

pytestmark = pytest.mark.integration


def test_a_symlinked_backup_is_replaced_not_followed(tmp_path: Path) -> None:
    directory = tmp_path / "project"
    init_project(directory, "Safety")
    sentinel = tmp_path / "victim"
    sentinel.write_text("keep me")
    os.symlink(sentinel, directory / ".project.backup.json")
    with pytest.raises(ValueError, match="must not be a symlink"):
        add_track(directory, 0, "Lead")
    assert sentinel.read_text() == "keep me"


def test_a_symlinked_project_file_is_refused(tmp_path: Path) -> None:
    directory = tmp_path / "project"
    init_project(directory, "Safety")
    sentinel = tmp_path / "victim"
    sentinel.write_text("{}")
    (directory / "lyrics.json").unlink()
    os.symlink(sentinel, directory / "lyrics.json")
    with pytest.raises(ValueError, match="must not be a symlink"):
        load_project(directory)


def test_a_read_only_project_opens_without_writing_a_lock(tmp_path: Path) -> None:
    directory = tmp_path / "project"
    init_project(directory, "Safety")
    directory.chmod(0o555)
    try:
        project, _ = load_project(directory)
        assert project["name"] == "Safety"
        assert not (directory / ".project.lock").exists()
    finally:
        directory.chmod(0o755)


def test_an_invalid_journal_is_not_applied(tmp_path: Path) -> None:
    directory = tmp_path / "project"
    init_project(directory, "Safety")
    project, lyrics = load_project(directory)
    schema = project["schema_version"]
    project["schema_version"] = 999
    lyrics["revision"] = project["revision"] = 1
    (directory / ".transaction.json").write_text(json.dumps({"project": project, "lyrics": lyrics}))
    with pytest.raises(ValueError, match="unsupported schema version"):
        load_project(directory)
    assert json.loads((directory / "project.json").read_text())["schema_version"] == schema


def test_a_journal_with_a_bad_state_hash_is_refused(tmp_path: Path) -> None:
    directory = tmp_path / "project"
    init_project(directory, "Safety")
    project, lyrics = load_project(directory)
    lyrics["revision"] = project["revision"] = 1
    journal = {"project": project, "lyrics": lyrics, "sha256": "0" * 64}
    (directory / ".transaction.json").write_text(json.dumps(journal))
    with pytest.raises(ValueError, match="recorded state hash"):
        load_project(directory)


def test_media_outside_the_project_is_not_resolved(tmp_path: Path) -> None:
    directory = tmp_path / "project"
    init_project(directory, "Safety")
    outside = tmp_path / "outside.wav"
    outside.write_bytes(b"audio")
    (directory / "inside.wav").write_bytes(b"audio")
    os.symlink(outside, directory / "link.wav")
    project = {"media": {"audio_path": "/etc/hostname"}}
    assert media_file(project, directory, "audio_path") is None
    project = {"media": {"audio_path": "link.wav"}}
    assert media_file(project, directory, "audio_path") is None
    project = {"media": {"audio_path": "inside.wav"}}
    assert media_file(project, directory, "audio_path") == (directory / "inside.wav").resolve()


def test_both_servers_set_nosniff_and_a_content_security_policy(tmp_path: Path) -> None:
    directory = tmp_path / "project"
    init_project(directory, "Safety")
    for app in (lyrics_app(directory), preview_app(directory)):
        with TestClient(
            app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)
        ) as client:
            response = client.get("/")
            assert response.headers["x-content-type-options"] == "nosniff"
            assert "default-src 'self'" in response.headers["content-security-policy"]


def test_worker_limits_are_bounded_and_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    limits = _worker_limits(SimpleNamespace(timeout_seconds=6))
    assert limits["memory_bytes"] >= 1024 * 1024
    assert limits["cpu_seconds"] == 36
    assert limits["processes"] >= 1
    monkeypatch.setenv("BEATWRIGHT_WORKER_MEMORY_MIB", "0")
    with pytest.raises(ValueError, match="positive integer"):
        _worker_limits(SimpleNamespace(timeout_seconds=6))


def test_operator_caps_clamp_a_project_that_raises_its_own_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BEATWRIGHT_TIMEOUT_SECONDS", "60")
    config = operator_config(
        {
            "schema_version": 1,
            "entries": ["scenes.main"],
            "timeout_seconds": 1e9,
            "input_bytes": 10**18,
        }
    )
    assert config.timeout_seconds == 60
    assert config.input_bytes == 1024 * 1024 * 1024


def test_the_osz_reader_caps_each_difficulty(tmp_path: Path) -> None:
    from beatwright.imports.beatmap import read_mapset_media

    archive = tmp_path / "mapset.osz"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as handle:
        handle.writestr("big.osu", b"AudioFilename: empress.ogg\n" + b"x" * (9 * 1024 * 1024))
    with pytest.raises(ValueError, match="byte budget"):
        read_mapset_media(archive, beatmap_id=5071829)


def test_the_editor_requires_its_run_token(tmp_path: Path) -> None:
    directory = tmp_path / "project"
    init_project(directory, "Safety")
    app = lyrics_app(directory, token="run-secret")
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        assert client.get("/").status_code == 403
        assert client.get("/?token=run-secret").status_code == 200
        assert client.get("/").status_code == 200


def test_two_editor_ports_can_share_one_browser(tmp_path: Path) -> None:
    directory = tmp_path / "project"
    init_project(directory, "Safety")
    with (
        TestClient(
            lyrics_app(directory, token="one"),
            base_url="http://127.0.0.1:8765",
            client=("127.0.0.1", 50000),
        ) as first,
        TestClient(
            lyrics_app(directory, token="two"),
            base_url="http://127.0.0.1:8766",
            client=("127.0.0.1", 50001),
        ) as second,
    ):
        assert first.get("/?token=one").status_code == 200
        second.cookies.update(first.cookies)
        assert second.get("/").status_code == 403
        assert second.get("/?token=two").status_code == 200
        first.cookies.update(second.cookies)
        assert first.get("/api/lyrics-state").status_code == 200
        assert second.get("/api/lyrics-state").status_code == 200


def test_initialization_can_be_retried_after_invalid_inputs(tmp_path: Path) -> None:
    root = tmp_path / "retry"
    song = tmp_path / "song.wav"
    with pytest.raises(ValueError, match="Audio file"):
        init_project(root, "Retry", audio=song, scaffold=True)
    assert not root.exists()
    root.mkdir()
    with pytest.raises(ValueError, match="Unknown template"):
        init_project(root, "Retry", template="missing", scaffold=True)
    assert not list(root.iterdir())
    song.write_bytes(b"recording")
    init_project(root, "Retry", audio=song, scaffold=True)
    assert load_project(root)[0]["media"]["audio_path"] == str(song)


@pytest.mark.parametrize("failure", ["lyrics.json", "project.json", "unlink"])
def test_journal_recovers_once_and_rejects_stale_or_foreign_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    import beatwright.project as store

    root = tmp_path / "song"
    init_project(root, "Song")
    journal = root / ".transaction.json"
    write = store._write_json
    unlink = Path.unlink

    def interrupt_write(path: Path, data: dict, *, compact: bool = False) -> None:
        if path.name == failure:
            raise OSError("interrupted")
        write(path, data, compact=compact)

    def interrupt_cleanup(path: Path, *args: object, **kwargs: object) -> None:
        if failure == "unlink" and path == journal:
            raise OSError("interrupted")
        unlink(path, *args, **kwargs)

    with monkeypatch.context() as faults:
        faults.setattr(store, "_write_json", interrupt_write)
        faults.setattr(Path, "unlink", interrupt_cleanup)
        with pytest.raises(OSError, match="interrupted"):
            add_track(root, 0, "Lead")
    raw = journal.read_bytes()
    assert load_project(root)[0]["tracks"][0]["name"] == "Lead"
    assert not journal.exists()
    add_track(root, 1, "Harmony")
    before = [(root / name).read_bytes() for name in ("project.json", "lyrics.json")]
    journal.write_bytes(raw)
    with pytest.raises(ValueError, match="Interrupted transaction"):
        load_project(root)
    assert before == [(root / name).read_bytes() for name in ("project.json", "lyrics.json")]
    assert journal.read_bytes() == raw

    other = tmp_path / "other"
    init_project(other, "Other")
    (other / journal.name).write_bytes(raw)
    with pytest.raises(ValueError, match="another project"):
        load_project(other)

    # The same project may have been edited by hand at the old revision.
    original = json.loads((root / ".project.backup.json").read_text())
    original.update(revision=0, name="Restored", tracks=[])
    (root / "project.json").write_text(json.dumps(original))
    with pytest.raises(ValueError, match=r"current project\.json"):
        load_project(root)


def test_project_lock_is_shared_across_process_temp_directories(tmp_path: Path) -> None:
    import subprocess
    import sys

    from beatwright.project import _project_lock

    root = tmp_path / "song"
    init_project(root, "Song")
    other_tmp = tmp_path / "other-tmp"
    other_tmp.mkdir()
    script = """
from pathlib import Path
import sys
from beatwright.project import ConflictError, add_track
print('ready', flush=True)
try:
    add_track(Path(sys.argv[1]), 0, 'second')
except ConflictError:
    print('conflict')
"""
    with _project_lock(root):
        child = subprocess.Popen(
            [sys.executable, "-c", script, str(root)],
            text=True,
            stdout=subprocess.PIPE,
            env={**os.environ, "TMPDIR": str(other_tmp)},
        )
        assert child.stdout and child.stdout.readline().strip() == "ready"
        with pytest.raises(subprocess.TimeoutExpired):
            child.wait(timeout=0.3)
        # Simulate the first writer completing its replacement under the lock.
        for name in ("lyrics.json", "project.json"):
            path = root / name
            item = json.loads(path.read_text())
            item["revision"] = 1
            path.write_text(json.dumps(item))
    output, _ = child.communicate(timeout=15)
    assert child.returncode == 0 and output.strip() == "conflict"
