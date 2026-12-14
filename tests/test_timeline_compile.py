"""The authored Timeline compiles, verifies and delivers through the reader."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from beatwright.author import Image, Transform, at_ms
from beatwright.compiler.config import configure_scenes, configure_timeline_build
from beatwright.compiler.timeline import sweep_peak
from beatwright.project import ConflictError, init_project
from beatwright.project.assets import import_font, import_image
from beatwright.runtime.timeline import verify_timeline

pytestmark = pytest.mark.integration

FONT = Path(__file__).resolve().parent / "fixtures/fonts/dejavu/DejaVuSans.ttf"


def project(tmp_path: Path, items: int = 96) -> Path:
    directory = tmp_path / "timeline"
    init_project(directory, "spike")
    dot = tmp_path / "dot.png"
    from PIL import Image

    Image.new("RGBA", (4, 4), (200, 40, 40, 255)).save(dot)
    import_image(directory, 0, "dot", dot)
    shutil.copyfile(FONT, directory / "mono.ttf")
    import_font(directory, 1, "mono", directory / "mono.ttf")
    (directory / "scenes" / "main.py").write_text(
        "from beatwright.author import Scene\n"
        "def build(ctx):\n"
        "    return Scene('main', ctx.canvas, ())\n",
        encoding="utf-8",
    )
    (directory / "scenes" / "spike.py").write_text(
        "from beatwright.author import Image, Text, Timeline, Transform, at_ms, srgb\n"
        "def build_timeline(ctx):\n"
        "    dot = ctx.asset('dot')\n"
        "    font = ctx.font('mono')\n"
        f"    items = []\n"
        f"    for i in range({items}):\n"
        "        t0 = (i * 3000) % 275000\n"
        "        items.append(Image(f'img_{i}', (at_ms(t0), at_ms(t0 + 15000)), 4.5, 4.5, dot,\n"
        "                           transform=Transform(((i % 40) * 20 + 40, (i % 22) * 22 + 40)),\n"
        "                           opacity=1 if i % 2 else 0.5))\n"
        "    for i in range(2):\n"
        "        items.append(Text(f'text_{i}', (at_ms(500 + i * 7000), at_ms(12000 + i * 7000)),\n"
        "                          text='Empress', font=font, font_size=64,\n"
        "                          transform=Transform((480, 270 + i * 60)), ink=srgb('#e55f44')))\n"
        "    return Timeline(ctx.canvas, tuple(items))\n",
        encoding="utf-8",
    )
    configure_scenes(directory, 2, ["scenes.main"])
    configure_timeline_build(directory, 3, "scenes.spike")
    return directory


def run(directory: Path, *arguments: str) -> str:
    return subprocess.run(
        [sys.executable, "-m", "beatwright.cli", *arguments, "--json"],
        check=True,
        capture_output=True,
        text=True,
        cwd=directory,
    ).stdout


def compile_timeline(directory: Path) -> dict[str, object]:
    return json.loads(run(directory, "compile-timeline", str(directory), "--revision", "4"))["data"]


def test_sweep_peak_counts_overlapping_lifetimes() -> None:
    def image(start: int, end: int) -> Image:
        return Image(
            "i",
            (at_ms(start), at_ms(end)),
            10,
            10,
            "sha256:" + "0" * 64,
            Transform((0, 0)),
        )

    assert sweep_peak((image(0, 10), image(5, 15), image(20, 30))) == 2
    with pytest.raises(ValueError, match="positive window"):
        sweep_peak((image(10, 10),))


def test_a_curve_outside_its_window_is_refused_at_compile(tmp_path: Path) -> None:
    directory = project(tmp_path)
    (directory / "scenes" / "spike.py").write_text(
        "from beatwright.author import Image, Timeline, at_ms, curve, tween\n"
        "def build_timeline(ctx):\n"
        "    dot = ctx.asset('dot')\n"
        "    fade = curve(0, (tween(at_ms(0), at_ms(2000), 0, 1),))\n"
        "    return Timeline(ctx.canvas, (\n"
        "        Image('early', (at_ms(0), at_ms(1000)), 4.5, 4.5, dot, opacity=fade),\n"
        "        Image('late', (at_ms(500), at_ms(1500)), 4.5, 4.5, dot, opacity=fade),\n"
        "    ))\n",
        encoding="utf-8",
    )
    configure_timeline_build(directory, 4, "scenes.spike")

    refused = subprocess.run(
        [
            sys.executable,
            "-m",
            "beatwright.cli",
            "compile-timeline",
            str(directory),
            "--revision",
            "5",
            "--json",
        ],
        capture_output=True,
        text=True,
        cwd=directory,
    )
    assert refused.returncode == 1
    message = json.loads(refused.stderr)["error"]["message"]
    assert "'early'" in message and "opacity" in message
    assert "outside its window" in message
    assert "0..1000" in message
    assert "2000" in message


def test_unchanged_timeline_reuses_every_page(tmp_path: Path) -> None:
    directory = project(tmp_path)
    first = compile_timeline(directory)
    second = json.loads(run(directory, "compile-timeline", str(directory), "--revision", "5"))[
        "data"
    ]
    assert second["pages"] == first["pages"]
    assert second["reused"] == second["pages"]
    assert (directory / "timeline" / "page-inputs.json").is_file()


def test_timeline_verification_captures_each_source_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from beatwright.compiler.registry import export_build
    from beatwright.render import images

    directory = project(tmp_path)
    original = images.capture_image
    calls: list[str] = []

    def counting(root: Path, reference: str) -> object:
        calls.append(reference)
        return original(root, reference)

    monkeypatch.setattr(images, "capture_image", counting)
    with export_build(directory) as build:
        assert build.timeline is not None
    assert len(calls) == len(set(calls))
    assert len(calls) < 96


def test_scene_inspection_skips_the_timeline_build(tmp_path: Path) -> None:
    from beatwright.compiler.registry import export_build

    directory = project(tmp_path)
    with export_build(directory, include_timeline=False) as build:
        assert build.timeline is None
        assert build.scenes()


def test_compile_timeline_verifies_and_registers(tmp_path: Path) -> None:
    directory = project(tmp_path)
    receipt = compile_timeline(directory)
    assert receipt["drawables"] == 98
    assert receipt["pages"] >= 1
    registered = json.loads((directory / "project.json").read_text())["compiled_timeline"]
    assert registered["sha256"] == receipt["timeline_sha256"]
    assert registered["revision"] == receipt["revision"]
    verify_timeline(
        directory / "timeline",
        directory,
        expected_sha256=receipt["timeline_sha256"],
        expected_canvas=(960, 540),
    )


def test_configured_timeline_accepts_an_optional_recorded_revision(tmp_path: Path) -> None:
    from beatwright.compiler.config import configured_timeline
    from beatwright.project import _write_json, load_project

    directory = project(tmp_path)
    record, _ = load_project(directory)
    record["compiled_timeline"] = {
        "directory": "timeline",
        "sha256": "a" * 64,
        "revision": 2,
    }
    _write_json(directory / "project.json", record)
    assert configured_timeline(directory).sha256 == "a" * 64
    record["compiled_timeline"]["inputs_sha256"] = "b" * 64
    _write_json(directory / "project.json", record)
    assert configured_timeline(directory).sha256 == "a" * 64
    record["compiled_timeline"]["inputs_sha256"] = "short"
    _write_json(directory / "project.json", record)
    with pytest.raises(ValueError, match="Invalid compiled timeline"):
        configured_timeline(directory)
    record["compiled_timeline"]["inputs_sha256"] = "b" * 64
    record["compiled_timeline"]["revision"] = 0
    _write_json(directory / "project.json", record)
    with pytest.raises(ValueError, match="Invalid compiled timeline"):
        configured_timeline(directory)


def test_compile_timeline_rejects_a_stale_revision(tmp_path: Path) -> None:
    directory = project(tmp_path)
    from beatwright.compiler.registry import export_build
    from beatwright.compiler.timeline import publish_timeline

    with pytest.raises(ConflictError), export_build(directory) as build:
        assert build.timeline is not None
        publish_timeline(directory, build.timeline, 9, capture_root=build.root)


def test_compiled_timeline_delivers_from_the_authoring_project(tmp_path: Path) -> None:
    directory = project(tmp_path, items=32)
    receipt = compile_timeline(directory)
    output = tmp_path / "delivery"
    json.loads(
        run(
            directory,
            "build",
            str(directory),
            "--target",
            "osu",
            "--output",
            str(output),
            "--name",
            "spike",
        )
    )
    assert "scene_build" in json.loads((directory / "project.json").read_text())
    assert (output / "spike.osb").is_file()
    assert (output / "sb").is_dir()
    storyboard = (output / "spike.osb").read_text(encoding="utf-8")
    assert storyboard.count("Sprite,") == receipt["drawables"]
    assert "Empress" not in storyboard  # Delivery bakes text into glyph sprites.


def test_preview_accepts_a_project_with_a_compiled_timeline(tmp_path: Path) -> None:
    from beatwright.preview.app import create_app

    directory = project(tmp_path)
    receipt = compile_timeline(directory)
    document = json.loads((directory / "project.json").read_text())
    configured = document["compiled_timeline"]
    app = create_app(
        directory,
        timeline=directory / configured["directory"],
        timeline_sha256=str(receipt["timeline_sha256"]),
    )
    assert app is not None


def test_pages_split_before_the_decoded_value_budget(tmp_path: Path) -> None:
    directory = project(tmp_path)
    (directory / "scenes" / "spike.py").write_text(
        "from beatwright.author import Image, Timeline, Transform, at_ms, curve, tween\n"
        "def build_timeline(ctx):\n"
        "    dot = ctx.asset('dot')\n"
        "    items = []\n"
        "    for i in range(64):\n"
        "        t0 = 1000 + i * 100\n"
        "        segments = tuple(\n"
        "            tween(at_ms(t0 + j), at_ms(t0 + j + 1),\n"
        "                  (float(j % 7), 0.0), (float((j + 1) % 7), 0.0))\n"
        "            for j in range(120)\n"
        "        )\n"
        "        items.append(Image(f'img_{i}', (at_ms(t0), at_ms(t0 + 121)), 4.5, 4.5, dot,\n"
        "                           transform=Transform(position=curve((0.0, 0.0), segments))))\n"
        "    return Timeline(ctx.canvas, tuple(items))\n",
        encoding="utf-8",
    )
    receipt = compile_timeline(directory)
    assert receipt["drawables"] == 64
    assert receipt["pages"] >= 4


def test_artwork_limits_are_operator_raisable(monkeypatch: pytest.MonkeyPatch) -> None:
    from beatwright.model.limits import artwork_limits

    monkeypatch.delenv("BEATWRIGHT_ARTWORK_PIXELS", raising=False)
    monkeypatch.delenv("BEATWRIGHT_ARTWORK_BYTES", raising=False)
    assert artwork_limits() == (64 * 1024 * 1024, 64 * 1024 * 1024)
    monkeypatch.setenv("BEATWRIGHT_ARTWORK_PIXELS", "268435456")
    assert artwork_limits()[0] == 268435456
    monkeypatch.setenv("BEATWRIGHT_ARTWORK_PIXELS", "0")
    with pytest.raises(ValueError, match=r"1\.\."):
        artwork_limits()


def test_a_stale_publication_keeps_the_previous_timeline(tmp_path: Path) -> None:
    from beatwright.compiler.registry import export_build
    from beatwright.compiler.timeline import publish_timeline

    directory = project(tmp_path, items=8)
    receipt = compile_timeline(directory)
    with export_build(directory) as build:
        assert build.timeline is not None
        with pytest.raises(ConflictError):
            publish_timeline(directory, build.timeline, 9, capture_root=build.root)
    verify_timeline(
        directory / "timeline",
        directory,
        expected_sha256=receipt["timeline_sha256"],
        expected_canvas=(960, 540),
    )
    assert not list(directory.glob(".timeline-*"))


def test_publication_uses_the_pages_opened_by_the_parent(tmp_path: Path) -> None:
    from unittest.mock import patch

    from beatwright.compiler.registry import export_build
    from beatwright.compiler.timeline import publish_timeline
    from beatwright.runtime import scene

    directory = project(tmp_path)
    with (
        patch.object(scene, "open_native", wraps=scene.open_native) as reader,
        export_build(directory) as build,
    ):
        assert build.timeline is not None
        scratch = Path(str(build.timeline["page_directory"]))
        compressed = sorted(scratch.glob("*.json.gz"))
        assert len(compressed) > 1
        assert list(scratch.glob("*.json")) == [scratch / "page-inputs.json"]
        receipt = publish_timeline(directory, build.timeline, 4, capture_root=build.root)
        pages = [
            call.args[0]
            for call in reader.call_args_list
            if call.args[0].id.startswith("timeline_page_")
        ]
        assert receipt["pages"] == len(compressed) == len(pages)
        assert len({page.id for page in pages}) == len(pages)
        for path in compressed:
            assert (directory / "timeline" / path.name).read_bytes() == path.read_bytes()


@pytest.mark.parametrize("change", ["page", "rows", "fidelity"])
def test_changed_verification_inputs_cannot_replace_a_timeline(tmp_path: Path, change: str) -> None:
    from beatwright.compiler.registry import export_build
    from beatwright.compiler.timeline import publish_timeline

    directory = project(tmp_path, items=8)
    receipt = compile_timeline(directory)
    prior = (directory / "project.json").read_bytes()
    with export_build(directory) as build:
        timeline = build.timeline
        assert timeline is not None and timeline["reused"]
        pages = timeline["pages"]
        assert isinstance(pages, list)
        if change == "page":
            path = next(Path(str(timeline["page_directory"])).glob("*.json.gz"))
            path.write_bytes(b"damaged")
            message = "differs from its manifest"
        else:
            if change == "rows":
                pages[0]["rows"][0]["id"] = "new_id"
            else:
                timeline["fidelity"] = [{}]
            message = "metadata changed"
        with pytest.raises(ValueError, match=message):
            publish_timeline(directory, timeline, 5, capture_root=build.root)
    assert not list(directory.glob(".timeline-*"))
    assert (directory / "project.json").read_bytes() == prior
    verify_timeline(
        directory / "timeline",
        directory,
        expected_sha256=receipt["timeline_sha256"],
        expected_canvas=(960, 540),
    )


def test_compile_with_a_single_worker_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = project(tmp_path)
    monkeypatch.setenv("BEATWRIGHT_WORKER_PROCESSES", "1")
    receipt = compile_timeline(directory)
    assert receipt["pages"] == 2
    assert receipt["drawables"] == 98


@pytest.mark.parametrize("failure", ["rename", "journal", "lyrics"])
def test_directory_and_registration_recover_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from beatwright import project as store
    from beatwright.build import compile_timeline as compile_project
    from beatwright.model import JsonObject

    directory = project(tmp_path, items=8)
    receipt = compile_timeline(directory)
    source = directory / "scenes" / "spike.py"
    source.write_text(source.read_text().replace("range(8)", "range(9)"))
    rename = Path.rename
    write = store._write_json

    def fail_install(path: Path, target: Path) -> Path:
        if (
            failure == "rename"
            and path.name.startswith(".timeline-")
            and target == directory / "timeline"
        ):
            raise OSError("simulated fault")
        return rename(path, target)

    def fail_write(path: Path, data: JsonObject, *, compact: bool = False) -> None:
        if (failure, path.name) in {("journal", ".transaction.json"), ("lyrics", "lyrics.json")}:
            raise OSError("simulated fault")
        write(path, data, compact=compact)

    with monkeypatch.context() as faults:
        faults.setattr(Path, "rename", fail_install)
        faults.setattr(store, "_write_json", fail_write)
        with pytest.raises(OSError, match="simulated fault"):
            compile_project(directory, 5)
    loaded, _ = store.load_project(directory)
    registered = loaded["compiled_timeline"]["sha256"]
    committed = failure == "lyrics"
    assert (registered != receipt["timeline_sha256"]) == committed
    assert loaded["revision"] == (6 if committed else 5)
    checked = verify_timeline(
        directory / "timeline", directory, expected_sha256=registered, expected_canvas=(960, 540)
    )
    assert checked["drawables"] == (11 if committed else 10)
    assert not list(directory.glob(".timeline-*"))
    retried = compile_project(directory, loaded["revision"])
    assert retried["revision"] == loaded["revision"] + 1
    assert retried["drawables"] == 11
    assert not list(directory.glob(".timeline-*"))
    assert not list(directory.glob(".previous-timeline-*"))


def test_timeline_publication_preserves_user_files_and_old_backups(tmp_path: Path) -> None:
    import os

    from beatwright.build import compile_timeline as compile_project

    root = project(tmp_path, items=8)
    with pytest.raises(ValueError, match="overlaps managed"):
        configure_scenes(root, 4, ["scenes.main"], ["scenes", "timeline"])
    backup = root / ".timeline-backup"
    backup.mkdir()
    (backup / "notes.txt").write_text("keep")
    os.utime(backup, (1, 1))
    target = root / "timeline"
    target.mkdir()
    source = target / "main.py"
    source.write_text("# authored")
    with pytest.raises(ValueError, match="Move the existing timeline"):
        compile_project(root, 4)
    assert source.read_text() == "# authored"
    source.rename(root / "main.py")
    compile_project(root, 4)
    manifest = (target / "manifest.json").read_bytes()
    notes = target / "notes.txt"
    notes.write_text("keep")
    with pytest.raises(ValueError, match=r"notes\.txt"):
        compile_project(root, 5)
    assert notes.read_text() == (backup / "notes.txt").read_text() == "keep"
    assert (target / "manifest.json").read_bytes() == manifest
