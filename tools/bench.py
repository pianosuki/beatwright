"""Check wall-clock budgets for interactive commands on a small project.

The budgets allow for shared runners in GitHub Actions.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter, process_time

from PIL import Image

from beatwright.compiler.config import configure_scenes, configure_timeline_build
from beatwright.project import init_project, load_project, redo, undo
from beatwright.project.assets import asset_path, import_image, import_images, list_assets

BUNDLE = Path(__file__).resolve().parents[1] / "src" / "beatwright" / "engine" / "bundle.json"

TIMELINE = """\
from beatwright.author import Image, Timeline, Transform, at_ms


def build_timeline(ctx):
    dot = ctx.asset('dot')
    return Timeline(ctx.canvas, tuple(
        Image(f'i{index}', (at_ms(0), at_ms(2000)), 8.5, 8.5, dot,
              transform=Transform((40 + index * 70, 270)))
        for index in range(12)
    ))
"""


def run(*arguments: str, cwd: Path | None = None) -> float:
    """Run one CLI invocation and return its wall-clock seconds."""
    started = perf_counter()
    subprocess.run(
        [sys.executable, "-m", "beatwright.cli", *arguments],
        check=True,
        capture_output=True,
        text=True,
        cwd=cwd,
        env={**os.environ, "BEATWRIGHT_ENGINE_BUNDLE": str(BUNDLE)},
    )
    return perf_counter() - started


def best(call: object, times: int = 3) -> float:
    """Return the shortest elapsed time across identical runs."""
    assert callable(call)
    return min(call() for _ in range(times))


def project(root: Path) -> Path:
    """Create the smallest project that exercises scenes and a timeline."""
    directory = root / "project"
    init_project(directory, "bench")
    dot = root / "dot.png"
    Image.new("RGBA", (4, 4), (200, 40, 40, 255)).save(dot)
    import_image(directory, 0, "dot", dot)
    (directory / "scenes/main.py").write_text(
        "from beatwright.author import Rect, Scene, Transform, at_ms\n"
        "def build(ctx):\n"
        "    return Scene('main', ctx.canvas, (Rect('r', (at_ms(0), at_ms(2000)),\n"
        "        40, 40, '#4488ff', transform=Transform((480, 270))),))\n",
        encoding="utf-8",
    )
    (directory / "scenes/spike.py").write_text(TIMELINE, encoding="utf-8")
    configure_scenes(directory, 1, ["scenes.main"])
    configure_timeline_build(directory, 2, "scenes.spike")
    return directory


def timeline_fps(directory: Path) -> float:
    """Sample, compose and rasterize twelve frames in one process."""
    from fractions import Fraction

    from beatwright.compiler.config import configured_timeline
    from beatwright.render.frames import render_draw_frames_svg
    from beatwright.runtime.timeline import TimelineSession
    from beatwright.runtime.timeline_raster import load_timeline_raster

    timeline = configured_timeline(directory)
    assert timeline is not None
    raster = load_timeline_raster()
    session = TimelineSession(timeline[0], expected_sha256=timeline[1])
    frames = 12
    try:
        started = perf_counter()
        for index in range(frames):
            frame = session.sample(Fraction(index * 1000, 30))
            svg = render_draw_frames_svg(
                960,
                540,
                [frame],
                directory=directory,
                transparent=raster is not None,
                flat_image_timeline=True,
                output_size=(960, 540),
                crop_flat_layers=raster is not None,
            )
            if raster is None:
                raise ValueError("The bench needs the compiled timeline raster")
            raster.render(svg, 960, 540, rgba=True)
        return frames / (perf_counter() - started)
    finally:
        session.close()


def image_imports(source: Path) -> list[dict[str, int | float | str]]:
    """Replay a prepared project's image registrations in two temporary projects."""
    items = list_assets(source)["assets"]
    if not items:
        raise ValueError("Choose a project with imported artwork")
    images = [(item["id"], asset_path(source, item["hash"])) for item in items]
    rows: list[dict[str, int | float | str]] = []
    reference = None
    for mode in ("serial", "batch"):
        with tempfile.TemporaryDirectory(prefix="beatwright-import-") as temporary:
            folder = Path(temporary)
            init_project(folder, "Import benchmark")
            revision = 0
            started, cpu = perf_counter(), process_time()
            if mode == "serial":
                for key, path in images:
                    revision = import_image(folder, revision, key, path)["revision"]
            else:
                revision = import_images(folder, 0, images)["revision"]
            wall_seconds, cpu_seconds = perf_counter() - started, process_time() - cpu
            saved, _ = load_project(folder)
            records = saved["imported_assets"]
            if reference is not None and records != reference:
                raise ValueError("Batch and serial image records differ")
            reference = records
            if {key: item["hash"] for key, item in records.items()} != {
                item["id"]: item["hash"] for item in items
            }:
                raise ValueError("Reimport changed the image IDs or hashes")
            rows.append(
                {
                    "mode": mode,
                    "images": len(images),
                    "revisions": revision,
                    "cpu_seconds": cpu_seconds,
                    "wall_seconds": wall_seconds,
                    "project_bytes": (folder / "project.json").stat().st_size,
                    "undo_entries": len(saved["history"]["undo"]),
                }
            )
            undo(folder, revision)
            expected = len(images) - 1 if mode == "serial" else 0
            if len(list_assets(folder)["assets"]) != expected:
                raise ValueError("Undo removed the wrong number of images")
            redo(folder, revision + 1)
            if load_project(folder)[0]["imported_assets"] != records:
                raise ValueError("Redo changed the artwork")
    return rows


def main() -> int:
    """Run the benchmarks and exit nonzero if any exceeds its time budget."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print the rows as JSON")
    parser.add_argument(
        "--image-project", type=Path, help="Compare serial and batch imports of the project PNGs"
    )
    args = parser.parse_args()
    if args.image_project is not None:
        results = image_imports(args.image_project)
        if args.json:
            print(json.dumps({"imports": results}, sort_keys=True))
        else:
            for result in results:
                print(
                    f"{result['mode']}   {result['images']} images   {result['cpu_seconds']:.2f} CPU s   "
                    f"{result['wall_seconds']:.2f} wall s   {result['revisions']} revisions   "
                    f"{result['project_bytes']} bytes"
                )
        return 0
    rows: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory(prefix="beatwright-bench-") as temporary:
        root = Path(temporary)
        directory = project(root)

        version = best(lambda: run("--version"))
        rows.append({"budget": 0.35, "measured": version, "name": "version", "unit": "s"})

        def imports() -> float:
            started = perf_counter()
            subprocess.run(
                [sys.executable, "-c", "import beatwright.cli"],
                check=True,
                capture_output=True,
                env={**os.environ, "BEATWRIGHT_ENGINE_BUNDLE": str(BUNDLE)},
            )
            return perf_counter() - started

        rows.append({"budget": 0.30, "measured": imports(), "name": "cli imports", "unit": "s"})

        still = root / "still.svg"
        first = best(lambda: run("render-still", str(directory), "500", str(still)), times=2)
        rows.append({"budget": 9.0, "measured": first, "name": "first still", "unit": "s"})

        plan = best(lambda: run("plan", str(directory), "--target", "osu"), times=2)
        rows.append({"budget": 15.0, "measured": plan, "name": "plan", "unit": "s"})

        run("compile-timeline", str(directory), "--revision", "3")
        rows.append(
            {
                "budget": 1.7,
                "measured": timeline_fps(directory),
                "name": "timeline frames",
                "unit": "fps",
            }
        )

    failures = 0
    for row in rows:
        measured = float(row["measured"])
        budget = float(row["budget"])
        passed = measured >= budget if row["name"] == "timeline frames" else measured <= budget
        failures += not passed
        row["passed"] = passed
        if not args.json:
            print(
                f"{'ok  ' if passed else 'FAIL'} {row['name']:<16} "
                f"{measured:.3f} {row['unit']} (budget {budget:g})"
            )
    if args.json:
        print(json.dumps({"rows": rows}, sort_keys=True))
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
