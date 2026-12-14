"""Test the local release wheels in four offline installs on AlmaLinux 9."""

from __future__ import annotations

import json
import platform
import select
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

DIST = Path("/candidate")


def page(console: Path, command: str, project: Path) -> None:
    """Require the installed server to answer a loopback request for its page."""
    args: list[str | Path] = [console, command, project, "--port", "0", "--json"]
    if command == "preview":
        args.append("--trust")
    with subprocess.Popen(args, stdout=subprocess.PIPE, text=True) as process:
        try:
            if process.stdout is None or not select.select([process.stdout], [], [], 30)[0]:
                raise TimeoutError(f"{command} did not report readiness")
            data = json.loads(process.stdout.readline())["data"]
            deadline = time.monotonic() + 20
            while True:
                try:
                    with urllib.request.urlopen(data["url"], timeout=5) as response:
                        if response.status != 200 or b"<html" not in response.read().lower():
                            raise ValueError(f"Unexpected {command} page")
                        print(f"Loaded {command} over loopback")
                        return
                except OSError:
                    if process.poll() is not None or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.1)
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


def exercise(extras: str) -> None:
    """Check dependency resolution and capabilities without preinstalling any extras."""
    work = Path.cwd() / (extras or "author")
    work.mkdir()
    python = work / "venv/bin/python"
    console = python.with_name("beatwright")
    subprocess.run([sys.executable, "-Im", "venv", python.parents[1]], check=True)
    pip = [str(python), "-Im", "pip", "--isolated", "--disable-pip-version-check"]
    requirement = f"beatwright[{extras}]" if extras else "beatwright"
    subprocess.run(
        [
            *pip,
            "install",
            "--no-index",
            "--only-binary=:all:",
            "--find-links",
            "/deps",
            "--find-links",
            DIST,
            "-c",
            DIST / "constraints.txt",
            requirement,
        ],
        check=True,
    )
    subprocess.run([*pip, "check"], check=True)

    def cli(*args: str | Path) -> dict[str, Any]:
        result: dict[str, Any] = json.loads(
            subprocess.check_output([console, *args, "--json"], cwd=work, timeout=90)
        )
        data: dict[str, Any] = result["data"]
        return data

    checks = cli("doctor")["checks"]
    engine = "engine" in extras
    editor = "editor" in extras
    if not (
        checks["python"]["supported"]
        and checks["text_rendering_ready"]
        and checks["shared_engine"]["installed"] == engine
        and checks["shared_engine"]["available"] == engine
        and checks["editor"]["available"] == editor
        and checks["ready"]["render"] == engine
        and checks["ready"]["preview"] == (editor and engine)
    ):
        raise ValueError(f"Unexpected capabilities for {requirement}: {checks}")
    print(requirement, checks["ready"])
    has_alignment = subprocess.check_output(
        [python, "-I", "-c", "from beatwright.alignment import available; print(available())"],
        cwd=work,
        text=True,
    ).strip()
    if has_alignment != str("alignment" in extras):
        raise ValueError(f"Unexpected alignment support for {requirement}")
    if "alignment" in extras:
        for language in ("en", "ja", "pt-BR"):
            status = cli("lyric", "status", language)
            if status["language"] != language or status["ready"] or not status["download_bytes"]:
                raise ValueError(f"Unexpected model status on a fresh install: {status}")
        project = work / "lyrics"
        cli("init", project)
        page(console, "lyrics", project)
    if not engine:
        return

    # The viewport worker is a separate executable with its own glibc linkage.
    rgba = subprocess.check_output(
        [
            python,
            "-I",
            "-c",
            "import sys; from beatwright.runtime.timeline_raster import load_timeline_raster; "
            "worker = load_timeline_raster(); "
            'svg = \'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="1"/>\'; '
            "sys.stdout.buffer.write(worker.render(svg, 2, 1, rgba=True))",
        ],
        cwd=work,
        timeout=30,
    )
    if rgba != bytes((12, 21, 32, 255)) * 2:
        raise ValueError("Unexpected timeline worker pixels")
    print("Verified timeline worker RGBA output")
    project = work / "project"
    cli("init", project, "--template", "scene")
    still = cli("render-still", project, "1000", work / "still.svg")
    if (still["width"], still["height"]) != (960, 540):
        raise ValueError(f"Unexpected canvas: {still}")
    delivery = work / "storyboard"
    cli("build", project, "--target", "osu", "--output", delivery)
    frame = cli("compare-delivery", project, delivery, "1000")
    if frame["mean_absolute_rgb_error"] != 0 or frame["pixels_over_16"] != 0:
        raise ValueError(f"Storyboard readback differs: {frame}")
    print("Readback", frame)
    if editor:
        page(console, "preview", project)
        page(console, "lyrics", project)


def main() -> None:
    """Fail if the test runs on a different ABI or with an unsupported interpreter."""
    print(platform.freedesktop_os_release()["PRETTY_NAME"], platform.libc_ver(), sys.version)
    if platform.libc_ver() != ("glibc", "2.34") or platform.machine() != "x86_64":
        raise ValueError("The release check needs x86-64 glibc 2.34")
    for receipt in sorted(DIST.glob("*.whl.sha256")):
        subprocess.run(["sha256sum", "--strict", "-c", receipt.name], cwd=DIST, check=True)
    for extras in ("", "engine", "engine,editor", "editor,alignment"):
        exercise(extras)


if __name__ == "__main__":
    main()
