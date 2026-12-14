"""Identity and transport for the optional compiled flat-image renderer."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Self

PACKAGE = Path(__file__).parents[1]

PROFILE = "beatwright.timeline_raster_viewport_v3"
RESVG_SOURCE_SHA256 = "67e3803f97b999e80cbf7c6ecdd07a8102204d92e1633cf48783720c521196bd"
EXECUTABLE = "beatwright-timeline-raster"


@dataclass(frozen=True, slots=True)
class TimelineRaster:
    """A verified executable for rasterizing timeline SVGs."""

    path: Path
    sha256: str

    def identity(self: Self) -> dict[str, str]:
        """Report the worker profile and executable digest."""
        return {"profile": PROFILE, "sha256": self.sha256}

    @contextmanager
    def capture(self: Self) -> Iterator[TimelineRaster]:
        """Keep the selected executable stable for all frames of one delivery."""
        with TemporaryDirectory(prefix=".beatwright-timeline-raster-") as staging:
            path = Path(staging) / EXECUTABLE
            shutil.copy2(self.path, path)
            with path.open("rb") as source:
                if hashlib.file_digest(source, "sha256").hexdigest() != self.sha256:
                    raise ValueError("Timeline raster executable changed before capture")
            yield TimelineRaster(path.resolve(), self.sha256)

    def render(
        self: Self,
        svg: str,
        width: int,
        height: int,
        *,
        rgba: bool = False,
        cancel: Callable[[], bool] | None = None,
    ) -> bytes:
        """Return a PNG or packed straight-alpha RGBA bytes in row order."""
        from beatwright.runtime.timeline import TimelineCanceled

        request: bytes | None = svg.encode("utf-8")
        command = [str(self.path), str(width), str(height)]
        if rgba:
            command.append("--rgba")
        with subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as process:
            try:
                if cancel is None:
                    output, errors = process.communicate(request)
                else:
                    while True:
                        if cancel():
                            raise TimelineCanceled("Timeline viewport raster canceled")
                        try:
                            output, errors = process.communicate(request, timeout=0.1)
                        except subprocess.TimeoutExpired:
                            # communicate retains the already-sent input and
                            # partial output when retried after a timeout.
                            request = None
                        else:
                            break
            except BaseException:
                if process.poll() is None:
                    process.kill()
                process.communicate()
                raise
        if process.returncode:
            detail = errors[-2048:].decode("utf-8", errors="replace").strip()
            raise ValueError(f"Timeline viewport raster failed: {detail or process.returncode}")
        if rgba and len(output) != width * height * 4:
            raise ValueError("Timeline viewport raster returned an invalid RGBA frame size")
        return output


def load_timeline_raster() -> TimelineRaster | None:
    """Load the configured timeline worker after verifying its identity."""
    from beatwright.runtime.engine import engine_directory

    configured = os.environ.get("BEATWRIGHT_TIMELINE_RASTER")
    directory = engine_directory()
    dev_bundle = directory is None or directory == PACKAGE / "engine"
    if not dev_bundle or (not configured and directory is not None):
        if directory is None:
            return None
        manifest = directory / "timeline-raster.json"
        if not manifest.exists():
            return None
        if manifest.stat().st_size > 4096:
            raise ValueError("Timeline raster manifest exceeds 4 KiB")
        record = json.loads(manifest.read_bytes())
        if (
            type(record) is not dict
            or set(record) != {"profile", "sha256"}
            or record["profile"] != PROFILE
        ):
            raise ValueError("Unrecognized packaged timeline raster manifest")
        path = manifest.with_name(EXECUTABLE)
    else:
        if not configured:
            return None
        record = None
        path = Path(configured).resolve()
    if not path.is_file() or path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("Timeline raster requires a compiled executable of at most 64 MiB")
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    if record is not None and record["sha256"] != digest:
        raise ValueError("Packaged timeline raster SHA-256 mismatch")
    try:
        identity = subprocess.run(
            [str(path), "--identity"], capture_output=True, check=False, timeout=5
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError("Timeline raster identity probe timed out") from error
    if identity.returncode or identity.stdout.strip() != PROFILE.encode("ascii"):
        raise ValueError("Timeline raster executable does not support the admitted viewport")
    return TimelineRaster(path, digest)
