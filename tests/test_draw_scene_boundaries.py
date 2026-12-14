"""Public capture and adapter boundaries independent of the native evaluator gate."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from beatwright.compiler.config import configure_scenes
from beatwright.compiler.registry import CodeRegistry, PublishedBuild
from beatwright.preview.app import create_app
from beatwright.project import init_project
from beatwright.targets.osu.export import build_osu
from beatwright.targets.osu.readback import render_osb_frame


def _entry(identity: str, fill: str) -> str:
    return f"""from beatwright.author import Scene, Rect, Transform, at_ms

def build(ctx):
    ctx.data("data/value.json")
    rect = Rect("r", (at_ms(100), at_ms(200)), 108, 54, {fill!r},
                transform=Transform(position=(480, 270)))
    return Scene({identity!r}, ctx.canvas, (rect,))
"""


@pytest.fixture
def captured(tmp_path: Path) -> tuple[Path, PublishedBuild, TestClient]:
    directory = tmp_path / "曲"
    init_project(directory, "Shapes")
    (directory / "data").mkdir()
    (directory / "data/value.json").write_text("1", encoding="utf-8")
    (directory / "scenes/z.py").write_text(_entry("z/赤 ?%#'", "#bb0000"), encoding="utf-8")
    (directory / "scenes/a.py").write_text(_entry("..", "#00bb00"), encoding="utf-8")
    configure_scenes(directory, 0, ["scenes.z", "scenes.a"])
    app = create_app(directory)
    registry = app.state.scene_registry
    registry.refresh()
    assert not registry.errors, registry.errors
    return (
        directory,
        registry.acquire(),
        TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)),
    )


def test_preview_urls_resolve_opaque_scene_ids_and_captured_annotations(
    captured: tuple[Path, PublishedBuild, TestClient],
) -> None:
    directory, build, client = captured
    state = client.get("/api/preview-state").json()
    assert [entry["id"] for entry in state["scenes"]] == ["z/赤 ?%#'", ".."]
    for descriptor in state["scenes"]:
        response = client.get(descriptor["scene_url"])
        assert response.status_code == 200, response.text
        scene = response.json()
        assert scene["id"] == descriptor["id"]
        assert scene["digest"] == hashlib.sha256(scene["manifest"].encode()).hexdigest()
        assert (
            scene["source_hash"]
            == hashlib.sha256((directory / scene["source_file"]).read_bytes()).hexdigest()
        )
        assert scene["data_dependencies"]["data/value.json"] == hashlib.sha256(b"1").hexdigest()
        assert client.get(descriptor["scene_url"].replace(build.id, "older")).status_code == 409


def test_osu_readback_preserves_declared_entry_order_and_half_open_visibility(
    captured: tuple[Path, PublishedBuild, TestClient], tmp_path: Path
) -> None:
    _, build, _ = captured
    output = tmp_path / "output"
    report = build_osu(build.root, output, _build=build)
    assert report["input_snapshot"]["build_id"] == build.id
    assert report["asset_files"] == 1
    for instant, expected in (
        (99, "#0c1520"),
        (100, "#00bb00"),
        (199, "#00bb00"),
        (200, "#0c1520"),
    ):
        frame = render_osb_frame(output, instant)
        assert bytes(frame.getpixel((480, 270))[:3]).hex() == expected[1:]


def test_identical_republication_refreshes_materialized_audio_path(tmp_path: Path) -> None:
    from beatwright.project import relink_audio

    directory = tmp_path / "曲"
    init_project(directory, "Song")
    song = tmp_path / "audio.wav"
    song.write_bytes(b"original captured bytes")
    relink_audio(directory, 0, song)
    (directory / "scenes/main.py").write_text(
        "from beatwright.author import Scene\n"
        "def build(ctx):\n"
        "    return Scene('main', ctx.canvas, ())\n",
        encoding="utf-8",
    )
    configure_scenes(directory, 1, ["scenes.main"])
    registry = CodeRegistry(directory)
    registry.refresh()
    first = registry.acquire()
    registry.refresh(force=True)
    second = registry.acquire()
    assert first is not second and first.id == second.id
    assert first.project["media"]["audio_path"] != second.project["media"]["audio_path"]
    assert Path(second.project["media"]["audio_path"]).read_bytes() == song.read_bytes()
