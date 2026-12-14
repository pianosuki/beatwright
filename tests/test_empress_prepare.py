"""Prepare The Empress with the timing and recording from its original difficulty."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import zipfile
from pathlib import Path

import pytest

PREPARE_PATH = Path(__file__).resolve().parents[1] / "examples" / "the-empress" / "prepare.py"
SPEC = importlib.util.spec_from_file_location("empress_prepare", PREPARE_PATH)
assert SPEC is not None and SPEC.loader is not None
PREPARE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PREPARE)

AUDIO = b"test recording"
DIFFICULTY = (
    b"osu file format v14\r\n[General]\r\nAudioFilename: empress.ogg\r\n"
    b"[Metadata]\r\nBeatmapID:5071829\r\n[TimingPoints]\r\n"
    b"-23,222.222222222222,4,3,1,80,1,0\r\n"
)


def mapset(tmp_path: Path, audio: bytes) -> Path:
    path = tmp_path / "source.osz"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("folder/Empress.osu", DIFFICULTY)
        archive.writestr(r"folder\Empress.ogg", audio)
        archive.writestr("other.mp3", b"another track")
    return path


@pytest.fixture(autouse=True)
def recording(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(PREPARE, "AUDIO_BYTES", len(AUDIO))
    monkeypatch.setattr(PREPARE, "AUDIO_SHA256", hashlib.sha256(AUDIO).hexdigest())


@pytest.mark.parametrize(
    ("contents", "message"),
    [(b"wrong", "containing"), (b"x" * len(AUDIO), "differs from the recording")],
)
def test_wrong_recording_is_rejected(tmp_path: Path, contents: bytes, message: str) -> None:
    destination = tmp_path / "project"
    with pytest.raises(ValueError, match=message):
        PREPARE.prepare(mapset(tmp_path, contents), destination, compile_timeline=False)
    assert not destination.exists()


def test_timing_document_groups_reviewed_words_by_line(tmp_path: Path) -> None:
    csv_text = (
        "cue_id,line_id,word,start_ms,end_ms\n"
        "L01W01,L01,Set,42643,42977\n"
        "L01W02,L01,me,43088,43310\n"
        "L02W01,L02,free,43421,43754\n"
    )
    document = PREPARE.timing_document(csv_text)
    assert document["schema_version"] == 1
    assert [len(phrase) for phrase in document["phrases"]] == [2, 1]
    assert document["phrases"][0][0] == {"text": "Set", "onset_ms": 42643, "release_ms": 42977}


def test_the_template_ships_only_reviewed_inputs() -> None:
    root = PREPARE_PATH.parent
    data = {path.name for path in (root / "template" / "data").iterdir()}
    assert {
        "lyric_cues.csv",
        "sections.csv",
        "solo.json",
        "character.json",
    } <= data
    assert not (root / "template" / "data" / "presentation.json").exists()
    assert (root / "template" / "scenes" / "score" / "lines.py").is_file()
    assert not (root / "template" / "timeline").exists()
    assert not (root / "template" / "data" / "solo_geometry.json").exists()
    assert not (root / "template" / "data" / "panels.json").exists()
    assert json.loads((root / "template" / "data" / "map-anchors.json").read_text())


def test_every_scene_module_is_copied(tmp_path: Path) -> None:
    destination = tmp_path / "project"
    (destination / "scenes").mkdir(parents=True)
    PREPARE.copy_scenes(PREPARE.TEMPLATE, destination)
    template = sorted(path.name for path in (PREPARE.TEMPLATE / "scenes").glob("*.py"))
    copied = sorted(path.name for path in (destination / "scenes").glob("*.py"))
    assert copied == template
    assert (destination / "scenes" / "score" / "__init__.py").is_file()


def test_recording_stays_on_project_filesystem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    from beatwright import project

    source = mapset(tmp_path, AUDIO)
    destination = tmp_path / "project"
    replace = Path.replace

    def separate_mounts(path: Path, target: Path) -> Path:
        if path.name == "empress.ogg" and not path.is_relative_to(destination):
            raise OSError(errno.EXDEV, "Cross-device rename")
        return replace(path, target)

    def stop_before_textures(*args: object) -> None:
        raise RuntimeError("recording linked")

    monkeypatch.setattr(Path, "replace", separate_mounts)
    monkeypatch.setattr(project, "put_tempo_map", stop_before_textures)
    with pytest.raises(RuntimeError, match="recording linked"):
        PREPARE.prepare(source, destination, compile_timeline=False)
    assert (destination / "beatmap.osu").read_bytes() == DIFFICULTY
    assert (destination / "empress.ogg").read_bytes() == AUDIO
    assert (
        json.loads((destination / "project.json").read_bytes())["media"]["audio_path"]
        == "empress.ogg"
    )
