"""The bundled demo creates a project with audio, tempo and a beat-synced scene."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from beatwright.demo import create_demo

pytestmark = pytest.mark.integration


def test_demo_writes_audio_tempo_and_scene(tmp_path: Path) -> None:
    directory = tmp_path / "demo"
    project = create_demo(directory)
    assert project["name"] == "Beatwright demo"
    document = json.loads((directory / "project.json").read_text())
    assert project == document
    assert document["tempo_map"][0]["quarter_ms"] == "1875/4"
    assert document["media"]["audio_path"] == "media/loop.wav"
    assert (directory / "media" / "loop.wav").stat().st_size > 100_000
    scene = (directory / "scenes" / "main.py").read_text()
    assert "offset_beats" in scene
    assert (directory / ".gitignore").is_file()
