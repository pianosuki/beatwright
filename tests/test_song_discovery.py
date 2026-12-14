"""Songs discovery reads Wine installs and config paths without touching mapsets."""

import os
from pathlib import Path

import pytest
from pytest import MonkeyPatch

from beatwright.imports.beatmap import discover_song_folders

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Wine path fixture is Linux only")


def test_wine_prefix_mapped_drive_pointer_and_relative_config(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    prefix = tmp_path / "custom-wine"
    install = prefix / "drive_c" / "Program Files" / "osu!"
    default_songs = install / "Songs"
    default_songs.mkdir(parents=True)
    mapped_drive = tmp_path / "separate-drive"
    custom_songs = mapped_drive / "Library" / "Songs"
    custom_songs.mkdir(parents=True)
    links = prefix / "dosdevices"
    links.mkdir(parents=True)
    (links / "d:").symlink_to(mapped_drive, target_is_directory=True)
    config = install / "osu!.tester.cfg"
    config.write_text('  beatmapdirectory = "D:\\Library\\Songs"\n', encoding="utf-8")

    pointer_install = prefix / "drive_c" / "Games" / "osu!"
    pointer_install.mkdir(parents=True)
    executable = pointer_install / "osu!.exe"
    executable.write_bytes(b"read-only fixture")
    relative_songs = pointer_install.parent / "Maps"
    relative_songs.mkdir()
    pointer_config = pointer_install / "osu!.pointer.cfg"
    pointer_config.write_text(r"BeatmapDirectory = ..\Maps" + "\n", encoding="utf-8")
    pointer = home / ".config" / "osu-wine" / "osupath"
    pointer.parent.mkdir(parents=True)
    pointer.write_text(r"C:\Games\osu!\osu!.exe" + "\n", encoding="utf-8")
    original = {path: path.read_bytes() for path in (config, pointer_config, pointer, executable)}

    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("WINEPREFIX", str(prefix))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    for key in ("LOCALAPPDATA", "APPDATA"):
        monkeypatch.delenv(key, raising=False)
    found = discover_song_folders()
    for expected in (default_songs, custom_songs, relative_songs):
        assert expected.resolve() in found
    assert len(found) == len(set(found))
    assert all(path.read_bytes() == data for path, data in original.items())
