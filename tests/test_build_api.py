"""Run the documented build workflow through the public Python API."""

from __future__ import annotations

import json
from collections.abc import Mapping
from fractions import Fraction
from pathlib import Path
from shutil import copyfile

import pytest
from PIL import Image

from beatwright import build
from beatwright.frames import open_timeline
from beatwright.project import (
    ConflictError,
    StaleTimelineError,
    init_project,
    load_project,
    put_output_profile,
)
from beatwright.project.assets import import_image

pytestmark = pytest.mark.integration
EXAMPLE = Path(__file__).resolve().parents[1] / "examples/compiled-timeline/timeline.py"


@pytest.fixture
def configured(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    initial = init_project(project, "Fade", scaffold=True)
    copyfile(EXAMPLE, project / "scenes/timeline.py")
    square = project / "square.png"
    Image.new("RGBA", (8, 8), "orange").save(square)
    art = import_image(project, initial["revision"], "square", square)
    receipt = build.configure_timeline_build(project, art["revision"], "scenes.timeline")
    assert receipt["revision"] == 2
    return project


def test_invalid_revision_and_missing_module_fail_before_compilation(tmp_path: Path) -> None:
    folder = tmp_path / "new"
    init_project(folder, "Untitled", scaffold=True)
    with pytest.raises(ValueError, match="nonnegative integer"):
        build.compile_timeline(folder, False)
    with pytest.raises(ConflictError, match="current revision 0"):
        build.compile_timeline(folder, 1)
    with pytest.raises(ValueError, match="Declare a timeline"):
        build.compile_timeline(folder, 0)
    with pytest.raises(TypeError, match="sequence"):
        build.configure_scenes(folder, 0, "scenes.main")
    first = build.configure_scenes(folder, 0, ["scenes.main"], ["scenes", "assets_data"])
    build.configure_scenes(folder, first["revision"], ["scenes.main"], timeout_seconds=22)
    assert load_project(folder)[0]["scene_build"]["roots"] == ["assets_data", "scenes"]


def test_compile_sample_and_deliver_with_saved_profiles(configured: Path) -> None:
    folder = configured
    profile = {"width": 160, "height": 90, "fps": 4, "crf": 22}
    put_output_profile(folder, 2, "video", profile)
    put_output_profile(folder, 3, "osu", {"budget_bytes": 1})
    receipt = build.compile_timeline(folder, 4)
    assert receipt["revision"] == 5
    assert receipt["drawables"] == receipt["pages"] == 1
    pin = receipt["timeline_sha256"]
    assert load_project(folder)[0]["compiled_timeline"]["sha256"] == pin
    with open_timeline(folder / "timeline", expected_sha256=pin) as frames:
        assert frames.sample(Fraction(500, 2))["drawables"][0]["opacity"] == 0.5
    output = folder / "build"
    with pytest.raises(ValueError, match=r"budget is 1$"):
        build.export_osu(folder, output / "osu")
    assert not (output / "osu").exists()
    build.export_osu(folder, output / "osu", budget_bytes=1_000_000)
    assert (output / "osu/beatwright.osb").is_file()
    build.export_video(folder, output / "video", crf=20)
    video = json.loads((output / "video/manifest.json").read_bytes())
    assert video["frame_count"] == 8
    assert video["profile"] == {**profile, "crf": 20}
    assert load_project(folder)[0]["revision"] == 5


@pytest.mark.parametrize("managed", [True, False])
def test_concurrent_edit_keeps_the_prior_timeline(
    configured: Path, monkeypatch: pytest.MonkeyPatch, managed: bool
) -> None:
    folder = configured
    prior = build.compile_timeline(folder, 2)
    original = build.publish_timeline
    captures: list[Path] = []

    def edit_before_install(
        directory: Path,
        timeline: Mapping[str, object],
        expected_revision: int,
        capture_root: Path,
    ) -> dict[str, object]:
        captures.append(capture_root)
        if managed:
            put_output_profile(directory, expected_revision, "video", {"fps": 25})
        else:
            with (directory / "scenes/timeline.py").open("a") as source:
                source.write("\n# saved while compiling\n")
        return original(directory, timeline, expected_revision, capture_root)

    with monkeypatch.context() as changes:
        changes.setattr(build, "publish_timeline", edit_before_install)
        with pytest.raises(ConflictError if managed else StaleTimelineError):
            build.compile_timeline(folder, prior["revision"])
    assert len(captures) == 1 and not captures[0].exists()
    assert not list(folder.glob(".timeline-*"))
    project, _ = load_project(folder)
    assert project["revision"] == 3 + managed
    assert project["compiled_timeline"]["sha256"] == prior["timeline_sha256"]
    with open_timeline(folder / "timeline", expected_sha256=prior["timeline_sha256"]) as frames:
        assert frames.sample(1000)["drawables"][0]["opacity"] == 1
    assert build.compile_timeline(folder, project["revision"])["revision"] == 4 + managed


def test_pinning_the_configured_timeline_does_not_bypass_staleness(configured: Path) -> None:
    folder = configured
    receipt = build.compile_timeline(folder, 2)
    pin = receipt["timeline_sha256"]
    with (folder / "scenes/timeline.py").open("a") as source:
        source.write("\n# new revision\n")
    for export in (build.export_playback, build.export_osu, build.export_video):
        with pytest.raises(StaleTimelineError):
            export(
                folder, folder / "build/output", timeline=folder / "timeline", timeline_sha256=pin
            )
    assert not (folder / "build/output").exists()
    result = build.export_playback(folder, folder / "playback", fps=4, allow_stale_timeline=True)
    assert result["frames"] == 8


def test_playback_never_partially_replaces_a_previous_export(configured: Path) -> None:
    folder = configured
    build.compile_timeline(folder, 2)
    with pytest.raises(ValueError, match="overlap"):
        build.export_playback(folder, folder / "timeline")
    with pytest.raises(ValueError, match="outside the project"):
        build.export_playback(folder, folder / "scenes")
    output = folder / "playback"
    build.export_playback(folder, output, fps=4, page_seconds=1)
    before = {p.name: p.read_bytes() for p in output.iterdir()}

    def interrupt(page: int, total: int) -> None:
        assert (page, total) == (1, 2)
        raise RuntimeError("interrupted")

    with pytest.raises(RuntimeError, match="interrupted"):
        build.export_playback(folder, output, fps=8, page_seconds=1, progress=interrupt)
    assert {p.name: p.read_bytes() for p in output.iterdir()} == before
    assert not list(folder.glob(".beatwright-playback-*"))
    (output / "0000.bin").write_bytes(b"edited")
    with pytest.raises(ValueError, match="modified"):
        build.export_playback(folder, output)
    assert (output / "0000.bin").read_bytes() == b"edited"
