"""Reuse a timeline page only when its complete input identity matches."""

from __future__ import annotations

import hashlib
import json
import os
import py_compile
import shutil
import subprocess
import sys
from pathlib import Path
from typing import ClassVar

import pytest
from PIL import Image

from beatwright.compiler.config import configure_scenes, configure_timeline_build
from beatwright.project import (
    add_track,
    import_timing,
    init_project,
    patch_word,
    snapshot,
)
from beatwright.project.assets import import_font, import_image
from beatwright.runtime.timeline import verify_timeline_publication

pytestmark = pytest.mark.integration

FONT = Path(__file__).resolve().parent / "fixtures/fonts/dejavu/DejaVuSans.ttf"


def _run(directory: Path, *arguments: str) -> dict[str, object]:
    result = subprocess.run(
        [sys.executable, "-m", "beatwright.cli", *arguments, "--json"],
        check=True,
        capture_output=True,
        text=True,
        cwd=directory,
    )
    return json.loads(result.stdout)["data"]


def _compile(directory: Path, revision: int) -> dict[str, object]:
    return _run(directory, "compile-timeline", str(directory), "--revision", str(revision))


def _timeline_status(directory: Path) -> dict[str, object]:
    status = _run(directory, "inspect", str(directory))["timeline"]
    assert isinstance(status, dict)
    return status


def _project(tmp_path: Path) -> tuple[Path, str, int]:
    directory = tmp_path / "project"
    init_project(directory, "page-cache")
    dot = tmp_path / "dot.png"
    Image.new("RGBA", (4, 4), (200, 40, 40, 255)).save(dot)
    import_image(directory, 0, "dot", dot)
    shutil.copyfile(FONT, directory / "mono.ttf")
    import_font(directory, 1, "mono", directory / "mono.ttf")
    track = add_track(directory, 2, "Lead")["track"]
    timing = tmp_path / "timing.json"
    timing.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "phrases": [[{"text": "one", "onset_ms": 0, "release_ms": 1000}]],
            }
        ),
        encoding="utf-8",
    )
    import_timing(directory, 3, str(track["id"]), timing)
    cue_id = str(snapshot(directory)["lyrics"]["phrases"][0]["words"][0]["id"])
    (directory / "scenes" / "main.py").write_text(
        "from beatwright.author import Scene\n"
        "def build(ctx):\n"
        "    return Scene('main', ctx.canvas, ())\n",
        encoding="utf-8",
    )
    (directory / "scenes" / "spike.py").write_text(
        "from beatwright.author import Image, Text, Timeline, Transform, at_ms\n"
        "def build_timeline(ctx):\n"
        "    dot = ctx.asset('dot')\n"
        "    font = ctx.font('mono')\n"
        "    items = [\n"
        "        Image(f'img_{i}', (at_ms(i * 10), at_ms(i * 10 + 500)), 4.5, 4.5, dot,\n"
        "              transform=Transform((i * 10 + 40, 40)))\n"
        "        for i in range(70)\n"
        "    ]\n"
        f"    items.append(Text('cue', (at_ms(0), at_ms(1000)), cue_text_id='{cue_id}',\n"
        "                      font=font, font_size=32, transform=Transform((480, 270))))\n"
        "    return Timeline(ctx.canvas, tuple(items))\n",
        encoding="utf-8",
    )
    configure_scenes(directory, 4, ["scenes.main"])
    configure_timeline_build(directory, 5, "scenes.spike")
    return directory, cue_id, 6


def test_wording_change_rebuilds_only_the_text_page(tmp_path: Path) -> None:
    directory, cue_id, revision = _project(tmp_path)
    first = _compile(directory, revision)
    assert first["pages"] == 2
    assert first["reused"] == 0

    patch_word(directory, revision + 1, cue_id, {"text": "two"})
    second = _compile(directory, revision + 2)
    assert second["pages"] == 2
    assert second["reused"] == 1

    index = json.loads((directory / "timeline" / "page-inputs.json").read_text(encoding="utf-8"))
    assert len(index["pages"]) == 2


def test_declared_python_dependency_tracks_bytes_and_keeps_other_pages(tmp_path: Path) -> None:
    directory, _, revision = _project(tmp_path)
    package = tmp_path / "geometry_helper"
    package.mkdir()
    (package / "__init__.py").write_text("from .curve import OFFSET as OFFSET\n", encoding="utf-8")
    curve = package / "curve.py"
    curve.write_text("OFFSET = 40\n", encoding="utf-8")
    py_compile.compile(str(curve), doraise=True)
    timeline = directory / "scenes" / "spike.py"
    timeline.write_text(
        timeline.read_text(encoding="utf-8")
        .replace("def build_timeline", "from geometry_helper import OFFSET\ndef build_timeline")
        .replace("i * 10 + 40, 40", "i * 10 + (OFFSET if i == 0 else 40), 40"),
        encoding="utf-8",
    )
    configured = _run(
        directory,
        "project",
        "scenes",
        str(directory),
        "scenes.main",
        "--python-dependency",
        "../geometry_helper",
        "--revision",
        str(revision),
    )
    assert configured["revision"] == revision + 1
    first = _compile(directory, revision + 1)
    second = _compile(directory, revision + 2)
    assert second["reused"] == 2
    assert second["timeline_sha256"] == first["timeline_sha256"]

    # Keep the old timestamp, size and bytecode of the external module.
    original = curve.stat()
    curve.write_text("OFFSET = 41\n", encoding="utf-8")
    os.utime(curve, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert _timeline_status(directory)["stale"]
    edited = _compile(directory, revision + 3)
    assert edited["reused"] == 1
    assert edited["timeline_sha256"] != second["timeline_sha256"]
    assert not _timeline_status(directory)["stale"]

    package.rename(tmp_path / "removed")
    assert _timeline_status(directory)["stale"]
    with pytest.raises(subprocess.CalledProcessError) as caught:
        _run(directory, "plan", "--target", "osu", str(directory))
    assert json.loads(caught.value.stderr)["error"]["code"] == "stale_timeline"
    with pytest.raises(subprocess.CalledProcessError) as caught:
        _compile(directory, revision + 4)
    assert "Missing Python dependency" in caught.value.stderr
    assert _timeline_status(directory)["sha256"] == edited["timeline_sha256"]


def test_dependency_change_after_capture_rejects_the_candidate(tmp_path: Path) -> None:
    from beatwright.compiler.inputs import capture_inputs
    from beatwright.compiler.registry import compile_inputs

    directory, _, revision = _project(tmp_path)
    module = tmp_path / "geometry_helper.py"
    module.write_text("OFFSET = 40\n", encoding="utf-8")
    timeline = directory / "scenes" / "spike.py"
    timeline.write_text(
        "from geometry_helper import OFFSET\n"
        + timeline.read_text(encoding="utf-8").replace("i * 10 + 40", "i * 10 + OFFSET"),
        encoding="utf-8",
    )
    configure_scenes(directory, revision, ["scenes.main"], python_dependencies=[str(module)])
    inputs = capture_inputs(directory)
    assert inputs.storage is not None
    try:
        module.write_text("raise RuntimeError('must use the leased module')\n", encoding="utf-8")
        with pytest.raises(ValueError, match="Inputs changed during compilation"):
            compile_inputs(inputs)
    finally:
        inputs.storage.cleanup()


def test_missing_page_index_rebuilds_without_failing(tmp_path: Path) -> None:
    directory, _, revision = _project(tmp_path)
    _compile(directory, revision)
    (directory / "timeline" / "page-inputs.json").unlink()
    second = _compile(directory, revision + 1)
    assert second["pages"] == 2
    assert second["reused"] == 0


def test_missing_previous_artwork_still_reuses_pages(tmp_path: Path) -> None:
    directory, _, revision = _project(tmp_path)
    _compile(directory, revision)
    (directory / "timeline" / "artwork-manifest.json").unlink()
    second = _compile(directory, revision + 1)
    assert second["pages"] == 2
    assert second["reused"] == 2


def test_corrupt_page_index_rebuilds_without_failing(tmp_path: Path) -> None:
    directory, _, revision = _project(tmp_path)
    _compile(directory, revision)
    (directory / "timeline" / "page-inputs.json").write_text("{not json", encoding="utf-8")
    second = _compile(directory, revision + 1)
    assert second["pages"] == 2
    assert second["reused"] == 0


def test_publication_check_rejects_a_changed_page_gzip(tmp_path: Path) -> None:
    directory, _, revision = _project(tmp_path)
    _compile(directory, revision)
    timeline = directory / "timeline"
    manifest_bytes = (timeline / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    artwork_manifest = json.loads((timeline / "artwork-manifest.json").read_text())
    page = manifest["pages"][0]
    (timeline / f"{page['gzip_sha256']}.json.gz").write_bytes(b"changed")
    with pytest.raises(ValueError, match="differs from its manifest"):
        verify_timeline_publication(
            timeline,
            directory,
            expected_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
            expected_canvas=(960, 540),
            artwork=artwork_manifest["assets"],
        )


def test_page_identity_covers_the_capture_producer(monkeypatch: pytest.MonkeyPatch) -> None:
    from beatwright.compiler import page_cache
    from beatwright.model.text import TextRasterTarget

    class Context:
        width = 960
        height = 540
        imported_fonts: ClassVar[dict[str, object]] = {}

    target = TextRasterTarget("canvas", 960, 540)
    monkeypatch.setattr(page_cache, "_capture_producer", lambda: ("first",))
    first = page_cache.page_input_sha256(Context(), target, (), 0, [], authored_ids=())
    monkeypatch.setattr(page_cache, "_capture_producer", lambda: ("second",))
    assert page_cache.page_input_sha256(Context(), target, (), 0, [], authored_ids=()) != first


def test_page_identity_covers_the_authored_ids() -> None:
    from beatwright.compiler import page_cache
    from beatwright.model.text import TextRasterTarget

    class Context:
        width = 960
        height = 540
        imported_fonts: ClassVar[dict[str, object]] = {}

    target = TextRasterTarget("canvas", 960, 540)
    first = page_cache.page_input_sha256(Context(), target, (), 0, [], authored_ids=("word",))
    renamed = page_cache.page_input_sha256(Context(), target, (), 0, [], authored_ids=("line",))
    assert first != renamed


def test_timeline_rejects_a_changed_artwork_manifest(tmp_path: Path) -> None:
    from beatwright.runtime.timeline import verify_timeline

    directory, _, revision = _project(tmp_path)
    receipt = _compile(directory, revision)
    timeline = directory / "timeline"
    artwork = timeline / "artwork-manifest.json"
    artwork.write_bytes(artwork.read_bytes() + b" ")
    with pytest.raises(ValueError, match="artwork manifest does not match"):
        verify_timeline(
            timeline,
            directory,
            expected_sha256=str(receipt["timeline_sha256"]),
            expected_canvas=(960, 540),
        )


@pytest.mark.parametrize("damage", ["manifest", "marker"])
def test_only_verified_manifest_rows_can_be_reused(tmp_path: Path, damage: str) -> None:
    from beatwright.runtime.timeline import VERIFICATION_FILE

    directory, _, revision = _project(tmp_path)
    first = _compile(directory, revision)
    path = directory / "timeline" / "manifest.json"
    original = path.read_bytes()
    if damage == "manifest":
        manifest = json.loads(original)
        manifest["pages"][0]["rows"][0]["id"] = "changed"
        path.write_text(json.dumps(manifest), encoding="utf-8")
    else:
        (path.parent / VERIFICATION_FILE).unlink()
    second = _compile(directory, revision + 1)
    assert second["reused"] == 0
    assert second["timeline_sha256"] == first["timeline_sha256"]
    assert path.read_bytes() == original


def test_changed_index_cannot_relabel_old_motion(tmp_path: Path) -> None:
    directory, _, revision = _project(tmp_path)
    _compile(directory, revision)
    path = directory / "timeline" / "page-inputs.json"
    original = json.loads(path.read_bytes())
    old_pages = json.loads((path.parent / "manifest.json").read_bytes())["pages"]
    key_by_digest = {v: k for k, v in original["pages"].items()}
    scene = directory / "scenes" / "spike.py"
    before = scene.read_text()
    scene.write_text(before.replace("i * 10 + 40, 40", "i * 10 + 80, 40"))
    assert _compile(directory, revision + 1)["reused"] == 0
    changed = json.loads(path.read_bytes())
    assert original["pages"].keys().isdisjoint(changed["pages"])

    # Restore the original shot, then try to associate its inputs with the
    # second shot's pages in their correct ordinal positions.
    scene.write_text(before)
    manifest = json.loads((path.parent / "manifest.json").read_bytes())
    index = {
        key_by_digest[old["sha256"]]: row["sha256"]
        for old, row in zip(old_pages, manifest["pages"], strict=True)
    }
    path.write_text(json.dumps({"version": original["version"], "pages": index}))
    assert _compile(directory, revision + 2)["reused"] == 0
    assert json.loads(path.read_bytes()) == original


def test_a_legacy_registration_rebuilds_once(tmp_path: Path) -> None:
    from beatwright.project import _write_json, load_project

    directory, _, revision = _project(tmp_path)
    _compile(directory, revision)
    project, _ = load_project(directory)
    del project["compiled_timeline"]["page_inputs_sha256"]
    _write_json(directory / "project.json", project)
    assert _compile(directory, revision + 1)["reused"] == 0
    assert _compile(directory, revision + 2)["reused"] == 2


def test_undoing_a_recompile_does_not_claim_the_old_publication_is_current(tmp_path: Path) -> None:
    from beatwright.project import redo, undo

    directory, cue_id, revision = _project(tmp_path)
    first = _compile(directory, revision)
    patch_word(directory, revision + 1, cue_id, {"text": "changed"})
    second = _compile(directory, revision + 2)
    assert first["timeline_sha256"] != second["timeline_sha256"]
    undo(directory, revision + 3)
    undo(directory, revision + 4)
    assert _timeline_status(directory)["stale"] is True
    redo(directory, revision + 5)
    redo(directory, revision + 6)
    assert _timeline_status(directory)["stale"] is False
