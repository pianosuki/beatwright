"""Both examples keep one unmodified difficulty and the recording it names."""

from __future__ import annotations

import hashlib
import importlib.util
import zipfile
from fractions import Fraction
from pathlib import Path

import pytest

from beatwright.imports.beatmap import read_beatmap, read_mapset_media

AUDIO = b"original recording"
MAP = (
    b"\xef\xbb\xbfosu file format v14\r\n[General]\r\nAudioFilename: edge_of_the_world.mp3\r\n"
    b"[Metadata]\r\nVersion:Duality\r\nBeatmapID:5796914\r\n"
    b"[TimingPoints]\r\n-23,222.222222222222,4.0,3,1,80,1,0\r\n"
    b"12421,-100,4,3,1,5,0,0\r\n[HitObjects]\r\n"
)


def mapset(tmp_path: Path, difficulty: bytes = MAP) -> Path:
    source = tmp_path / "source.osz"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("song/Other.osu", MAP.replace(b"5796914", b"123456"))
        archive.writestr("song/Duality.osu", difficulty)
        archive.writestr(r"song\Edge_Of_The_World.MP3", AUDIO)
        archive.writestr("edge_of_the_world.mp3", b"unrelated")
        archive.writestr("song/published.osb", b"old storyboard")
        archive.writestr("song/sb/texture.png", b"unneeded")
    return source


def test_edge_setup_preserves_only_the_requested_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = Path(__file__).resolve().parents[1] / "examples/edge-of-the-world/prepare.py"
    spec = importlib.util.spec_from_file_location("edge_prepare", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "AUDIO_BYTES", len(AUDIO))
    monkeypatch.setattr(module, "AUDIO_SHA256", hashlib.sha256(AUDIO).hexdigest())
    source = mapset(tmp_path)
    original = source.read_bytes()
    project = tmp_path / "new directory"
    module.prepare(source, project)
    assert {file.name for file in project.iterdir()} == {"edge_of_the_world.mp3", "beatmap.osu"}
    assert (project / "edge_of_the_world.mp3").read_bytes() == AUDIO
    assert (project / "beatmap.osu").read_bytes() == MAP
    assert source.read_bytes() == original
    with pytest.raises(ValueError, match="empty destination"):
        module.prepare(source, project)


def test_tempo_agrees_with_the_saved_difficulty(tmp_path: Path) -> None:
    media = read_mapset_media(mapset(tmp_path), beatmap_id=5796914)
    folder = tmp_path / "copy"
    audio = media.write_to(folder)
    imported = read_beatmap(folder / "beatmap.osu")
    assert imported.audio_path == audio
    assert imported.tempo == media.tempo
    (point,) = media.tempo
    assert point.start_ms == Fraction(-23)
    assert point.quarter_ms == Fraction("222.222222222222")
    assert (point.numerator, point.denominator) == (4, 4)


@pytest.mark.parametrize("existing", ["beatmap.osu", "edge_of_the_world.mp3"])
def test_media_writes_never_replace_files(tmp_path: Path, existing: str) -> None:
    media = read_mapset_media(mapset(tmp_path), beatmap_id=5796914)
    folder = tmp_path / "copy"
    folder.mkdir()
    (folder / existing).write_bytes(b"local edits")
    with pytest.raises(FileExistsError):
        media.write_to(folder)
    assert list(folder.iterdir()) == [folder / existing]
    assert (folder / existing).read_bytes() == b"local edits"


@pytest.mark.parametrize(
    ("name", "contents", "error"),
    [
        ("other/copy.osu", MAP, "More than one difficulty"),
        ("song/edge_of_the_world.mp3", AUDIO, "Expected one copy"),
        (r"..\escape.osu", MAP, "escapes"),
    ],
)
def test_ambiguous_or_unsafe_members_fail(
    tmp_path: Path, name: str, contents: bytes, error: str
) -> None:
    source = mapset(tmp_path)
    with zipfile.ZipFile(source, "a") as archive:
        archive.writestr(name, contents)
    with pytest.raises(ValueError, match=error):
        read_mapset_media(source, beatmap_id=5796914)


@pytest.mark.parametrize("name", [b"../away.mp3", b"C:\\song.ogg", b"program.py", b"/song.mp3"])
def test_audio_must_be_a_local_recording(tmp_path: Path, name: bytes) -> None:
    source = mapset(tmp_path, MAP.replace(b"edge_of_the_world.mp3", name))
    with pytest.raises(ValueError, match="beside the difficulty"):
        read_mapset_media(source, beatmap_id=5796914)


def test_missing_difficulty_does_not_fall_back_to_another_map(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="5071829"):
        read_mapset_media(mapset(tmp_path), beatmap_id=5071829)
