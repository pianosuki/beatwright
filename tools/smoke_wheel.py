"""Install a wheel offline and try the author, preview and export workflows."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
FONT = ROOT / "examples/timed-lyrics/font/NotoSansCJKjp-Regular.otf"


def run(args: Sequence[str | Path], cwd: Path, *, env: Mapping[str, str] | None = None) -> str:
    """Run a checked command and return its text output."""
    return subprocess.check_output(args, cwd=cwd, env=env, text=True)


def verify_installed_wheel(wheel: Path, site: Path) -> None:
    """Compare the installed files with the candidate, including native binaries."""
    with ZipFile(wheel) as archive:
        for entry in archive.infolist():
            # Installers rewrite RECORD to include generated scripts and metadata.
            if entry.is_dir() or entry.filename.endswith(".dist-info/RECORD"):
                continue
            path = site / entry.filename
            if not path.resolve().is_relative_to(site.resolve()) or not path.is_file():
                raise ValueError(f"Missing installed file from {wheel.name}: {entry.filename}")
            if path.read_bytes() != archive.read(entry):
                raise ValueError(f"Installed file differs from {wheel.name}: {entry.filename}")


def install(wheels: Sequence[Path], work: Path, *, requirements: Sequence[Path] = ()) -> Path:
    """Install local wheels with the cached editor dependencies in a fresh venv."""
    # Clear engine overrides so the checks see only the installed wheel files.
    os.environ.pop("BEATWRIGHT_ENGINE_BUNDLE", None)
    os.environ.pop("BEATWRIGHT_TIMELINE_RASTER", None)
    environment = work / "venv"
    run(
        [
            "uv",
            "sync",
            "--locked",
            "--offline",
            "--no-dev",
            "--extra",
            "editor",
            "--no-install-project",
            "--python",
            sys.executable,
        ],
        ROOT,
        env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(environment)},
    )
    python = environment / "bin/python"
    # Resolve archived example pins and extras against the local wheels.
    # Disable caching because rebuilt wheels can reuse filenames and versions.
    options: list[str | Path] = ["--no-index", "--no-cache"]
    if requirements:
        for path in requirements:
            options.extend(("-r", path))
    else:
        options.append("--no-deps")
    run(["uv", "pip", "install", "--offline", *options, "--python", python, *wheels], work)
    run(["uv", "pip", "check", "--python", python], work)

    site = run([python, "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], work)
    for wheel in wheels:
        verify_installed_wheel(wheel, Path(site.strip()))
    return python


def _installed_workflows(python: Path, work: Path) -> dict[str, int]:
    """Exercise packaging and reader recovery outside the source checkout."""
    env = {**os.environ, "PYTHONNOUSERSITE": "1"}
    # Clear Python path overrides for the CLI subprocesses.
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    tasks = ("guided-export", "timeline-reader", "delivery-search")
    result = subprocess.run(
        [
            python,
            "-I",
            ROOT / "tools/agent_eval.py",
            "--json",
            *(flag for task in tasks for flag in ("--task", task)),
        ],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise ValueError(f"Installed agent workflows failed:\n{result.stdout}\n{result.stderr}")
    report = json.loads(result.stdout)
    checks = {task["task"]: len(task["checks"]) for task in report["tasks"] if task["passed"]}
    if set(checks) != set(tasks) or not all(checks.values()):
        raise ValueError(f"Incomplete installed agent workflows: {report}")
    return checks


def smoke(wheel: Path, engine: Path | None, work: Path, browser: bool) -> dict[str, object]:
    """Install offline wheels and exercise their authoring and delivery workflows."""
    wheels = [wheel] if engine is None else [wheel, engine]
    python = install(wheels, work)
    environment = python.parent.parent

    def cli(*args: str | int | Path) -> dict[str, Any]:
        output = run([python, "-I", "-m", "beatwright.cli", *map(str, args), "--json"], work)
        return cast(dict[str, Any], json.loads(output)["data"])

    console = environment / "bin/beatwright"
    doctor = json.loads(run([console, "doctor", "--json"], work))["data"]
    checks = doctor["checks"]
    module = run([python, "-I", "-c", "import beatwright; print(beatwright.__file__)"], work)
    if not Path(module.strip()).resolve().is_relative_to(environment):
        raise ValueError("Beatwright resolved outside the installed environment")
    run([python, "-I", ROOT / "tools/check_example_api.py", "--check-wheel"], work)
    if "FINISH_LAST_PULSE" not in cli("guide", "agent")["markdown"]:
        raise ValueError("The installed agent guide is missing or out of date")
    recovery = cli("guide", "workflow", "--section", "when-a-build-fails")
    if not recovery["markdown"].startswith("## When a build fails"):
        raise ValueError("Cannot read the installed recovery instructions")
    if cli("capabilities", "check", "archive")["path"] != ["check", "archive"]:
        raise ValueError("Cannot discover archive verification")
    if engine is None:
        if checks["shared_engine"]["available"] or doctor["exit_code"] != 0:
            raise ValueError(f"Authoring-only install is not clean: {checks}")
        return {"wheel": wheel.name, "runtime": checks, "authoring_only": True}
    if doctor["exit_code"] != 0 or not all(
        (
            checks["python"]["supported"],
            checks["shared_engine"]["available"],
            checks["text_rendering_ready"],
            checks["video_dependencies_ready"],
        )
    ):
        raise ValueError(f"Incomplete installed environment: {checks}")
    tools = run(
        [
            python,
            "-I",
            "-c",
            (
                "from beatwright.runtime.timeline_raster import load_timeline_raster; "
                "print(load_timeline_raster().path)"
            ),
        ],
        work,
    )
    worker = Path(tools.strip())
    if not worker.is_relative_to(environment) or not os.access(worker, os.X_OK):
        raise ValueError(f"The wheel did not install an executable timeline worker: {worker}")

    compiled = work / "fade"
    opacity = run([python, "-I", ROOT / "examples/compiled-timeline/run.py", compiled], work)
    if opacity.splitlines() != ["250 ms  opacity 0.5", "1000 ms  opacity 1.0"]:
        raise ValueError(f"Python timeline example returned unexpected samples: {opacity}")
    run(
        [
            python,
            "-I",
            "-c",
            "from pathlib import Path; from beatwright.build import export_osu; "
            "export_osu(Path('fade'), Path('sprites'))",
        ],
        work,
    )
    assert cli("timeline", "frame", compiled / "timeline", 250)["drawables"][0]["opacity"] == 0.5

    source = compiled / "scenes/timeline.py"
    source.write_text(source.read_text().replace("at_ms(500)", "at_ms(1000)"))
    cli("timeline", "compile", compiled, "--revision", "current")
    for instant, expected in ((250, 0.25), (1000, 1.0)):
        sample = cli("timeline", "frame", compiled / "timeline", instant)
        assert sample["drawables"][0]["opacity"] == expected

    first = work / "first-scene"
    cli("init", first)
    changed = cli("set-settings", first, '{"name":"First scene"}', "--revision", 0)
    stale = subprocess.run(
        [console, "set-settings", first, '{"name":"Stale edit"}', "--revision", "0", "--json"],
        cwd=work,
        capture_output=True,
        text=True,
        check=False,
    )
    if stale.returncode != 4 or json.loads(stale.stderr)["error"]["code"] != "stale_revision":
        raise ValueError("The installed command did not report a stale project revision")
    assert cli("inspect", first)["project"]["revision"] == changed["revision"]
    still = cli("render-still", first, 1000, work / "first.svg")
    assert still["width"] == 960 and still["height"] == 540
    planned = cli("plan", first, "--target", "osu")
    assert planned["ready"], planned
    storyboard = cli("build", first, "--target", "osu", "--output", work / "storyboard")
    cli("render-delivery", work / "storyboard", 1000, work / "readback.png")
    comparison = cli("compare-delivery", first, work / "storyboard", 1000)
    video = cli(
        "build",
        first,
        "--target",
        "video",
        "--output",
        work / "video",
        "--width",
        320,
        "--height",
        180,
        "--fps",
        24,
    )
    assert video["frame_count"] == 48

    lyrics = work / "歌詞"
    cli("init", lyrics)
    track = cli("track", "add", lyrics, "歌詞", "--language", "ja", "--revision", 0)["track"]["id"]
    cli(
        "lyric",
        "timing",
        lyrics,
        track,
        ROOT / "examples/timed-lyrics/timing.json",
        "--revision",
        1,
    )
    cli("import", "font", lyrics, "jp", FONT, "--revision", 2)
    shutil.copyfile(ROOT / "examples/timed-lyrics/main.py", lyrics / "scenes/main.py")
    cue = cli("scene", "inspect", lyrics, "timed-lyrics", "--time-ms", 700)
    assert cue["frame"]["drawables"], cue
    lyric_video = cli(
        "build",
        lyrics,
        "--target",
        "video",
        "--output",
        work / "lyrics-video",
        "--width",
        320,
        "--height",
        180,
        "--fps",
        12,
    )
    second = cli("inspect", lyrics)["lyrics"]["phrases"][0]["words"][1]
    cli("cue", "move", lyrics, 200, second["id"], "--revision", 3)
    gap = cli("scene", "inspect", lyrics, "timed-lyrics", "--time-ms", 700)
    assert not gap["frame"]["drawables"], gap
    moved = cli("scene", "inspect", lyrics, "timed-lyrics", "--time-ms", 820)
    assert moved["frame"]["drawables"] == cue["frame"]["drawables"], moved

    result: dict[str, object] = {
        "wheel": wheel.name,
        "engine_wheel": engine.name if engine else None,
        "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
        "engine_wheel_sha256": hashlib.sha256(engine.read_bytes()).hexdigest() if engine else None,
        "runtime": checks,
        "agent_checks": _installed_workflows(python, work),
        "storyboard_commands": storyboard["command_count"],
        "readback": comparison,
        "video_sha256": video["video_sha256"],
        "video_frames": video["frame_count"],
        "lyrics_video_frames": lyric_video["frame_count"],
    }
    if browser:
        browser_env = {**os.environ, "BEATWRIGHT_PYTHON": str(python)}
        result["browser"] = json.loads(
            run(["node", ROOT / "tools/check-code-preview.cjs"], work, env=browser_env)
        )
        result["lyrics_editor"] = json.loads(
            run(["node", ROOT / "tools/check-lyrics-editor.cjs"], work, env=browser_env)
        )
    return result


def main() -> None:
    """Run the installed wheel checks in a disposable environment."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("--engine", type=Path)
    parser.add_argument("--browser", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="beatwright-installed-") as directory:
        engine = args.engine.resolve() if args.engine else None
        print(
            json.dumps(smoke(args.wheel.resolve(), engine, Path(directory), args.browser), indent=2)
        )


if __name__ == "__main__":
    main()
