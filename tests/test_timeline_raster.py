"""Regression checks for the native timeline raster process boundary."""

from __future__ import annotations

import base64
import hashlib
import io
import subprocess
from pathlib import Path
from typing import Self

import pytest
from PIL import Image
from pytest import MonkeyPatch

from beatwright.runtime.timeline import TimelineCanceled
from beatwright.runtime.timeline_raster import TimelineRaster, load_timeline_raster


def test_capture_freezes_executable_contents(tmp_path: Path) -> None:
    source = tmp_path / "worker"
    source.write_bytes(b"verified worker")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    raster = TimelineRaster(source, digest)
    with raster.capture() as frozen:
        source.write_bytes(b"replacement")
        assert frozen.path.read_bytes() == b"verified worker"
        assert frozen.identity() == raster.identity()
    assert not frozen.path.exists()
    with pytest.raises(ValueError, match="changed before capture"), raster.capture():
        pytest.fail("Mutated executable was captured")


@pytest.mark.parametrize("rgba", [False, True])
def test_render_cancellation_terminates_and_drains_worker(
    tmp_path: Path, monkeypatch: MonkeyPatch, rgba: bool
) -> None:
    class Process:
        returncode = None
        received = None
        drained = False

        def communicate(
            self: Self, request: bytes | None = None, timeout: float | None = None
        ) -> tuple[bytes, bytes]:
            if self.returncode is None:
                self.received = request
                raise subprocess.TimeoutExpired("worker", timeout)
            self.drained = True
            return b"", b""

        def poll(self: Self) -> None:
            return self.returncode

        def kill(self: Self) -> None:
            self.returncode = -1

    process = Process()

    class Running:
        def __enter__(self: Self) -> Process:
            return process

        def __exit__(self: Self, *_: object) -> None:
            assert process.returncode == -1 and process.drained

    monkeypatch.setattr(
        "beatwright.runtime.timeline_raster.subprocess.Popen", lambda *_, **__: Running()
    )
    cancellation = iter([False, True])
    raster = TimelineRaster(tmp_path / "worker", "a" * 64)
    with pytest.raises(TimelineCanceled, match="viewport raster canceled"):
        raster.render("<svg/>", 64, 64, rgba=rgba, cancel=lambda: next(cancellation))
    assert process.received == b"<svg/>"


@pytest.mark.parametrize("length", [0, 15, 17])
def test_worker_rejects_misaligned_frames(tmp_path: Path, length: int) -> None:
    path = tmp_path / "short-worker"
    path.write_text(f"#!/bin/sh\nprintf '%s' '{'x' * length}'\n")
    path.chmod(0o700)
    raster = TimelineRaster(path, "a" * 64)
    with pytest.raises(ValueError, match="invalid RGBA frame size"):
        raster.render("<svg/>", 2, 2, rgba=True)


@pytest.mark.integration
def test_raw_video_matches_png_and_picks_up_artwork_changes() -> None:
    worker = load_timeline_raster()
    assert worker is not None
    frames = []
    with worker.capture() as raster:
        for color in [(255, 20, 4, 183), (0, 12, 231, 95)]:
            source = Image.new("RGBA", (96, 72))
            source.paste(color, (8, 9, 40, 53))
            png = io.BytesIO()
            source.save(png, "PNG")
            asset = base64.b64encode(png.getvalue()).decode("ascii")
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" width="96" height="72">'
                '<g opacity=".61" transform="rotate(-4 48 36)">'
                f'<image width="96" height="72" href="data:image/png;base64,{asset}"/>'
                "</g></svg>"
            )
            raw = raster.render(svg, 96, 72, rgba=True)
            with Image.open(io.BytesIO(raster.render(svg, 96, 72))) as expected:
                assert raw == expected.convert("RGBA").tobytes()
            frames.append(raw)
    assert frames[0] != frames[1]
