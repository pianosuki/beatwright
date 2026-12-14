"""Inspect both compiled representations through the public reader."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import cast

import pytest
from PIL import Image

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import PathExposure, PathFrame, PathTint, capture_paths, path_timeline
from beatwright.build import compile_timeline, configure_scenes, configure_timeline_build
from beatwright.compiler.path_pages import build_path_pages
from beatwright.frames import TimelineChangedError, TimelineReader, open_timeline
from beatwright.model import JsonObject
from beatwright.project import init_project
from beatwright.project.assets import import_image
from beatwright.runtime import timeline
from beatwright.runtime.path_timeline import PathSession

pytestmark = pytest.mark.integration

_SPRITES = """\
from beatwright.author import Image, Scene, Timeline, Transform, at_ms

def build(ctx):
    return Scene('main', ctx.canvas, ())

def build_timeline(ctx):
    dot = ctx.asset('dot')
    items = [Image(f'dot_{i}', (at_ms(i), at_ms(i + 1)), 4.5, 4.5, dot) for i in range(64)]
    items.append(Image('late', (at_ms(1000), at_ms(2000)), 4.5, 4.5, dot,
                       transform=Transform((25, 40))))
    return Timeline(ctx.canvas, tuple(items))
"""

_PATHS = """\
from beatwright.author import Scene, at_ms
from beatwright.author.paths import capture_paths, path_timeline

def build(ctx):
    return Scene('main', ctx.canvas, ())

def draw(t, frame):
    frame.stroke('rim', [(3, 4, 1), (26, 6, 1)])

def build_timeline(ctx):
    return path_timeline(capture_paths(draw, canvas=ctx.canvas,
                         during=(at_ms(0), at_ms(1200)), fps=30))
"""


def _publish(project: Path, revision: int) -> str:
    return compile_timeline(project, revision)["timeline_sha256"]


@pytest.fixture
def sprites(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    init_project(project, "Frame reader")
    image = tmp_path / "dot.png"
    Image.new("RGBA", (4, 4), (200, 40, 40, 255)).save(image)
    import_image(project, 0, "dot", image)
    (project / "scenes/main.py").write_text(_SPRITES)
    configure_scenes(project, 1, ["scenes.main"])
    configure_timeline_build(project, 2, "scenes.main")
    _publish(project, 3)
    return project / "timeline"


@pytest.fixture
def paths(tmp_path: Path) -> Path:
    def draw(time: Fraction, frame: PathFrame) -> None:
        frame.stroke("rim", [(3, 4, 1), (26, 6, 1)])

    def exposure(time: Fraction) -> PathExposure:
        return PathExposure(16, 235, wipe=(8, 2), tint=PathTint((81, 90, 240)))

    clip = capture_paths(draw, canvas=Canvas(32, 18), during=(at_ms(0), at_ms(3000)), fps=60)
    manifest = build_path_pages(path_timeline(clip, exposure=exposure), tmp_path)
    manifest["source_sha256"] = "1" * 64
    assert len(manifest["pages"]) > 4  # Opening evicts the first page from the seek cache.
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    return tmp_path


def _cli_frame(directory: Path, *time: str) -> JsonObject:
    result = subprocess.run(
        [sys.executable, "-m", "beatwright.cli", "timeline-frame", str(directory), *time, "--json"],
        check=True,
        capture_output=True,
        text=True,
    )
    return cast("JsonObject", json.loads(result.stdout)["data"])


def test_sprite_data_exact_time_and_reuse(sprites: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (sprites.parent / "scenes/main.py").write_text(
        "raise AssertionError('executed project code')\n"
    )
    pages, index, canvas = timeline.load_timeline(sprites)
    before_first_boundary = 1 - Fraction(1, 2**64)
    times = (0, before_first_boundary, Fraction(3, 2), -1, 2000)
    expected = [
        timeline.sample_timeline_frame(sprites, pages, index, t, canvas=canvas) for t in times
    ]
    assert expected[0] == _cli_frame(sprites, "0")
    assert expected[0]["drawables"] and expected[0] == expected[1] != expected[2]
    assert expected[-1]["drawables"] == expected[-2]["drawables"] == []

    digest = hashlib.sha256((sprites / "manifest.json").read_bytes()).hexdigest()
    with open_timeline(sprites, expected_sha256=digest) as reader:
        assert isinstance(reader, TimelineReader)
        assert reader.manifest_sha256 == digest
        assert reader.sample(0) == expected[0]

        def unexpected_page_read(*args: object, **kwargs: object) -> None:
            pytest.fail("Repeated sampling should use the open page plan")

        with monkeypatch.context() as patch:
            patch.setattr(timeline, "_open_page", unexpected_page_read)
            assert reader.sample(before_first_boundary) == expected[1]
        assert [reader.sample(t) for t in times[2:]] == expected[2:]

    reader.close()
    assert reader.manifest_sha256 == digest
    with pytest.raises(ValueError, match="closed"):
        reader.sample(0)


def test_connected_path_data_and_exact_held_time(paths: Path) -> None:
    clock = Fraction(1000, 24)
    with PathSession(paths) as prior:
        expected = prior.inspect(clock)
    assert expected["time_ms"] == "125/3"
    assert expected["sample_ms"] == "100/3"
    assert expected["exposure"]["wipe"] == [8, 2]
    assert expected["exposure"]["tint"]["yuv"] == [81, 90, 240]
    assert expected == _cli_frame(paths, "0", "--index", "1", "--fps", "24")

    reader = open_timeline(paths)
    assert reader.sample(clock) == expected
    assert reader.sample(0)["sample_ms"] == "0"
    assert reader.sample(3000)["sample_ms"] is None
    for bad in (True, False, 0.0, float("nan"), "0", None):
        with pytest.raises(TypeError, match="int or Fraction"):
            reader.sample(cast("int", bad))
    with pytest.raises(ValueError, match="exact query limit"):
        reader.sample(Fraction(1, 1 << 4096))
    reader.close()
    with pytest.raises(ValueError, match="closed"):
        reader.sample(0)


def test_manifest_pin_and_existing_missing_manifest(paths: Path) -> None:
    with pytest.raises(ValueError, match="lowercase SHA-256"):
        open_timeline(paths, expected_sha256="invalid")
    with pytest.raises(TimelineChangedError, match=r"manifest changed.*Reopen"):
        open_timeline(paths, expected_sha256="0" * 64)
    with pytest.raises(FileNotFoundError, match=r"manifest\.json"):
        open_timeline(paths / "missing")


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_uncached_page_errors_survive_with_same_manifest(paths: Path, damage: str) -> None:
    manifest = json.loads((paths / "manifest.json").read_bytes())
    page = paths / (manifest["pages"][0]["sha256"] + ".bwp")
    with open_timeline(paths) as reader:
        if damage == "missing":
            page.unlink()
            with pytest.raises(FileNotFoundError) as error:
                reader.sample(0)
            assert error.value.filename == str(page)
        else:
            page.write_bytes(b"corrupt")
            with pytest.raises(
                ValueError, match="Path file does not match its manifest"
            ) as corrupt:
                reader.sample(0)
            assert type(corrupt.value) is ValueError


@pytest.mark.parametrize("cross_kind", [False, True])
def test_republish_during_uncached_read(
    sprites: Path, cross_kind: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_sample = timeline.TimelineSession.sample
    project = sprites.parent
    replaced_digest = ""

    def republish(session: timeline.TimelineSession, clock: Fraction | int) -> JsonObject:
        nonlocal replaced_digest
        source = _PATHS if cross_kind else _SPRITES.replace("(25, 40)", "(35, 40)")
        (project / "scenes/main.py").write_text(source)
        replaced_digest = _publish(project, 4)
        # The old session still asks for the old digest of a page it never loaded.
        return original_sample(session, clock)

    with open_timeline(sprites) as reader:
        assert reader.sample(0)["drawables"]
        with monkeypatch.context() as patch:
            patch.setattr(timeline.TimelineSession, "sample", republish)
            with pytest.raises(TimelineChangedError, match=r"manifest changed.*Reopen") as changed:
                reader.sample(1000)
        assert isinstance(changed.value.__context__, FileNotFoundError)
        assert changed.value.__suppress_context__
        with pytest.raises(TimelineChangedError, match="manifest changed"):
            reader.sample(0)

    with open_timeline(sprites, expected_sha256=replaced_digest) as reopened:
        assert reopened.sample(1000)
        assert (reopened.sample(1000).get("kind") == "connected_paths") == cross_kind


def test_manifest_change_during_successful_sample(
    paths: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_inspect = PathSession.inspect

    def inspect(session: PathSession, clock: Fraction | int) -> JsonObject:
        result = original_inspect(session, clock)
        manifest = paths / "manifest.json"
        manifest.write_bytes(manifest.read_bytes().replace(b"1" * 64, b"2" * 64))
        return result

    with open_timeline(paths) as reader:
        monkeypatch.setattr(PathSession, "inspect", inspect)
        with pytest.raises(TimelineChangedError, match=r"manifest changed.*Reopen"):
            reader.sample(0)


def test_manifest_change_during_open_closes_session(
    paths: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_verify = PathSession._verify
    original_close = PathSession.close
    closed = False

    def verify(session: PathSession, stop: Callable[[], bool] | None) -> None:
        original_verify(session, stop)
        (paths / "manifest.json").unlink()  # The gap between the publication renames.

    def close(session: PathSession) -> None:
        nonlocal closed
        original_close(session)
        closed = True

    monkeypatch.setattr(PathSession, "_verify", verify)
    monkeypatch.setattr(PathSession, "close", close)
    with pytest.raises(TimelineChangedError, match=r"manifest changed.*Reopen"):
        open_timeline(paths)
    assert closed
