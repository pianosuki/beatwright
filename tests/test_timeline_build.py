"""The timeline module setting validates against declared source roots."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from beatwright.compiler.config import configure_scenes, configure_timeline_build
from beatwright.project import ConflictError, init_project, validate


def project(tmp_path: Path) -> Path:
    directory = tmp_path / "spike"
    init_project(directory, "spike")
    (directory / "scenes" / "main.py").write_text(
        "from beatwright.author import Scene\n"
        "def build(ctx):\n"
        "    return Scene('main', ctx.canvas, ())\n",
        encoding="utf-8",
    )
    configure_scenes(directory, 0, ["scenes.main"])
    return directory


def declare_timeline_module(directory: Path) -> None:
    (directory / "scenes" / "empress.py").write_text("", encoding="utf-8")


def rewrite_without_scene_build(directory: Path) -> None:
    value = json.loads((directory / "project.json").read_text())
    del value["scene_build"]
    (directory / "project.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def test_configure_timeline_build_stores_the_module(tmp_path: Path) -> None:
    directory = project(tmp_path)
    declare_timeline_module(directory)
    receipt = configure_timeline_build(directory, 1, "scenes.empress")
    assert receipt["revision"] == 2
    stored = json.loads((directory / "project.json").read_text())["timeline_build"]
    assert stored == {"schema_version": 1, "module": "scenes.empress"}


def test_configure_timeline_build_requires_scene_roots_first(tmp_path: Path) -> None:
    directory = project(tmp_path)
    declare_timeline_module(directory)
    rewrite_without_scene_build(directory)
    with pytest.raises(ValueError, match="scene modules"):
        configure_timeline_build(directory, 1, "scenes.empress")


def test_timeline_module_must_live_inside_declared_roots(tmp_path: Path) -> None:
    directory = project(tmp_path)
    (directory / "empress.py").write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="declared source root"):
        configure_timeline_build(directory, 1, "empress")


def test_stale_revisions_are_rejected(tmp_path: Path) -> None:
    directory = project(tmp_path)
    declare_timeline_module(directory)
    with pytest.raises(ConflictError, match="revision"):
        configure_timeline_build(directory, 5, "scenes.empress")


def test_validate_reports_unknown_timeline_build_fields(tmp_path: Path) -> None:
    directory = project(tmp_path)
    value = json.loads((directory / "project.json").read_text())
    value["timeline_build"] = {"schema_version": 1, "module": "scenes.empress", "extra": 1}
    (directory / "project.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    lyrics = {
        "schema_version": 2,
        "revision": 0,
        "phrases": [],
        "alignment": {"schema_version": 1, "jobs": []},
        "reimport_pending": [],
    }
    issues = validate(value, lyrics)
    assert any(issue["kind"] == "timeline_build" for issue in issues)


@pytest.mark.parametrize(
    "paths",
    [
        ["../scenes"],
        ["../data.py"],
        ["../beatwright"],
        ["../os.py"],
        ["../same.py", "../sub/same"],
        ["../bad-name"],
        ["../helper.txt"],
    ],
)
def test_captured_dependencies_cannot_redirect_project_or_runtime_imports(
    tmp_path: Path, paths: list[str]
) -> None:
    directory = project(tmp_path)
    original = (directory / "project.json").read_bytes()
    with pytest.raises(ValueError, match=r"dependencies|author package"):
        configure_scenes(directory, 1, ["scenes.main"], python_dependencies=paths)
    assert (directory / "project.json").read_bytes() == original


def test_reconfiguring_scenes_preserves_dependencies_until_explicit_clear(tmp_path: Path) -> None:
    directory = project(tmp_path)
    configure_scenes(directory, 1, ["scenes.main"], python_dependencies=["../geometry.py"])
    configure_scenes(directory, 2, ["scenes.main"], timeout_seconds=20)
    record = directory / "project.json"
    stored = json.loads(record.read_text())["scene_build"]
    assert stored["python_dependencies"] == ["../geometry.py"]
    configure_scenes(directory, 3, ["scenes.main"], python_dependencies=[])
    cleared = json.loads(record.read_text())["scene_build"]
    assert "python_dependencies" not in cleared
    assert cleared["timeout_seconds"] == 20
