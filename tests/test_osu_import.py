"""The osu! import accepts an archive, copies media and records its metadata."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from beatwright.imports.beatmap import init_from_osu
from beatwright.targets.osu.export import build_osu

BEATMAP = """osu file format v14

[General]
AudioFilename: song.ogg
AudioLeadIn: 0

[Metadata]
Title: Demo
Artist: Artist
Creator: Mapper
Version: Normal

[TimingPoints]
0,468.75,4,2,1,50,1,0
"""


def archive(path: Path, *extra: tuple[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as stream:
        stream.writestr("Artist - Demo (Mapper) [Normal].osu", BEATMAP)
        stream.writestr("song.ogg", b"OggS demo")
        for name, data in extra:
            stream.writestr(name, data)
    return path


def test_archive_copies_media_and_records_metadata(tmp_path: Path) -> None:
    source = archive(tmp_path / "map.osz")
    project = init_from_osu(tmp_path / "project", source)
    assert project["name"] == "Artist - Demo"
    assert project["source"]["artist"] == "Artist"
    assert project["source"]["creator"] == "Mapper"
    project_root = tmp_path / "project"
    document = json.loads((project_root / "project.json").read_text())
    assert project == document
    audio = project_root / document["media"]["audio_path"]
    assert audio == project_root / "media" / "song.ogg"
    assert audio.read_bytes() == b"OggS demo"
    source_path = project_root / document["source"]["source_path"]
    assert source_path.is_file()
    assert source_path.parent == project_root / "sources" / "mapset"


def test_difficulty_honours_the_template_and_returns_all_media_edits(tmp_path: Path) -> None:
    source = tmp_path / "set" / "map.osu"
    source.parent.mkdir()
    source.write_text(BEATMAP + '\n[Events]\n0,0,"art.png",0,0\n')
    source.with_name("song.ogg").write_bytes(b"OggS demo")
    Image.new("RGB", (4, 4)).save(source.with_name("art.png"))
    directory = tmp_path / "draft"
    result = init_from_osu(directory, source, template="beat-timing")
    assert result == json.loads((directory / "project.json").read_text())
    assert result["source"]["source_path"] == str(source)
    assert result["media"] == {"audio_path": "media/song.ogg", "background_path": "media/art.png"}
    assert "bar-" in (directory / "scenes/main.py").read_text()


def test_archive_rejects_a_member_that_escapes_the_directory(tmp_path: Path) -> None:
    source = archive(tmp_path / "map.osz", ("../evil.osu", b"bad"))
    with pytest.raises(ValueError, match="escapes"):
        init_from_osu(tmp_path / "project", source)


def test_archive_orbit_keeps_simultaneous_heads_and_skips_spinners(tmp_path: Path) -> None:
    source = archive(
        tmp_path / "map.osz",
        (
            "A.osu",
            (
                BEATMAP + "\n[HitObjects]\n30,50,800,8,0,990\n40,70,1000,5,0\n10,80,1000,1,2\n"
            ).encode(),
        ),
    )
    project = tmp_path / "orbit"
    result = init_from_osu(project, source, template="orbit", start_ms=750, end_ms=1100)
    assert result == json.loads((project / "project.json").read_text())
    assert (project / result["source"]["source_path"]).name == "A.osu"
    assert result["timeline_build"]["module"] == "scenes.main"
    assert result["scene_build"]["timeout_seconds"] > 6
    assert "pixel" in result["imported_assets"]
    phrase = json.loads((project / "data/phrase.json").read_text())
    assert [(h["time_ms"], h["sound"]) for h in phrase["attacks"]] == [(1000, 0), (1000, 2)]
    assert phrase["ruleset"] == "osu"
    assert phrase["attacks"][0] == {
        "time_ms": 1000,
        "kind": "circle",
        "sv": None,
        "sound": 0,
        "end_ms": None,
        "column": None,
        "source_id": 1,
    }


@pytest.mark.parametrize(
    ("start", "end", "message"),
    [(None, 10, "start-ms"), (5, 5, "start-ms"), (2, 9, "No circles")],
)
def test_bad_or_empty_phrase_leaves_no_draft(
    tmp_path: Path, start: int | None, end: int, message: str
) -> None:
    source = tmp_path / "score.osu"
    source.write_text(BEATMAP + "\n[HitObjects]\n40,60,9,1,0\n")
    project = tmp_path / "draft"
    with pytest.raises(ValueError, match=message):
        init_from_osu(project, source, template="orbit", start_ms=start, end_ms=end)
    assert not project.exists()


def test_the_recorded_source_path_stays_inside_the_project(tmp_path: Path) -> None:
    source = archive(tmp_path / "map.osz")
    directory = tmp_path / "project"
    init_from_osu(directory, source)
    value = json.loads((directory / "project.json").read_text())
    path = value["source"]["source_path"]
    assert not path.startswith("/")
    assert (directory / path).is_file()
    assert str(tmp_path) not in json.dumps(value)


def test_imported_project_builds_the_resolved_filename(tmp_path: Path) -> None:
    source = archive(tmp_path / "map.osz")
    directory = tmp_path / "project"
    init_from_osu(directory, source)
    result = build_osu(directory, tmp_path / "output")
    assert result["osb_name"] == "Artist - Demo (Mapper)"
    assert (tmp_path / "output" / "Artist - Demo (Mapper).osb").is_file()


def test_orbit_can_open_inside_a_hold_without_retriggering(tmp_path: Path) -> None:
    source = tmp_path / "map" / "keys.osu"
    source.parent.mkdir(exist_ok=True)
    source.write_text(
        BEATMAP.replace("[General]", "[General]\nMode:3") + "\n[HitObjects]\n20,10,150,128,0,1500\n"
    )
    project = tmp_path / "shot"
    init_from_osu(project, source, template="orbit", start_ms=200, end_ms=1400)
    data = json.loads((project / "data/phrase.json").read_text())
    assert data["attacks"] == []
    assert data["carry_in"][0]["time_ms"] == 150
    assert data["carry_in"][0]["end_ms"] == 1500
    with pytest.raises(ValueError, match="No taps"):
        init_from_osu(tmp_path / "empty", source, template="orbit", start_ms=1500, end_ms=1800)


def test_capture_allows_only_the_selected_archive_folder_inside_project(tmp_path: Path) -> None:
    from beatwright.compiler.inputs import external_roots

    source = archive(tmp_path / "set.osz", ("songs/demo/chart.osu", BEATMAP.encode()))
    folder = tmp_path / "project"
    project = init_from_osu(folder, source, difficulty="songs/demo/chart.osu")
    roots, mapping = external_roots(project, folder)
    assert roots["media/mapset"] == folder / "sources/mapset/songs/demo"
    assert mapping["source"] == "media/mapset/chart.osu"
    other = folder / "sources/mapset-other"
    other.mkdir()
    (other / "chart.osu").write_text(BEATMAP)
    (folder / "sources/mapset/alias").symlink_to(other, target_is_directory=True)
    for path in ("sources/mapset-other/chart.osu", "sources/mapset/alias/chart.osu"):
        project["source"]["source_path"] = path
        with pytest.raises(ValueError, match="overlap"):
            external_roots(project, folder)
