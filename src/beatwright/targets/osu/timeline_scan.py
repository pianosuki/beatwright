"""Check a long sequence of song times with one readback and a bounded report."""

from __future__ import annotations

import hashlib
import json
import math
import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from statistics import median
from tempfile import NamedTemporaryFile
from typing import IO

from beatwright.model import JsonObject
from beatwright.targets.osu.timeline_compare import _check_stop, _comparison, _Stop

_MAX_TIMES = 65536
_MAX_INPUT_BYTES = 1024 * 1024
_MAX_OUTPUT_BYTES = 64 * 1024 * 1024


def _validate_times(at_ms: Sequence[int]) -> None:
    if not 1 <= len(at_ms) <= _MAX_TIMES or any(
        type(t) is not int or not 0 <= t <= 2147483647 for t in at_ms
    ):
        raise ValueError("Expected 1 to 65536 integer checkpoints from 0 to 2147483647 ms")


def read_checkpoints(path: Path) -> list[int]:
    """Read an explicit JSON array of song milliseconds."""
    with path.open("rb") as source:
        data = source.read(_MAX_INPUT_BYTES + 1)
    if len(data) > _MAX_INPUT_BYTES:
        raise ValueError("Checkpoint file exceeds 1 MiB")
    try:
        times = json.loads(data)
    except RecursionError as error:
        raise ValueError("Expected a flat checkpoint array") from error
    if not isinstance(times, list):
        raise ValueError("Expected a JSON array of song milliseconds")
    _validate_times(times)
    return times


@contextmanager
def _output(path: Path | None) -> Iterator[IO[bytes] | None]:
    if path is None:
        yield None
        return
    if path.exists() or path.is_symlink():
        raise FileExistsError(f"Choose a new frame report path. An entry already exists at {path}")
    with NamedTemporaryFile(dir=path.parent, prefix=".frames-") as file:
        yield file.file
        file.flush()
        os.link(file.name, path)


def scan_timeline_delivery(
    directory: Path,
    folder: Path,
    at_ms: Sequence[int],
    *,
    frames_out: Path | None = None,
    stop: _Stop = None,
) -> JsonObject:
    """Compare sprite geometry at up to 65,536 millisecond checkpoints.

    For frames with matched visible sprites, measure the largest corner
    displacement. Count visibility mismatches separately. Write the optional
    JSON Lines report only after a successful scan and manifest check.
    """
    _validate_times(at_ms)
    times = sorted(set(at_ms))
    frames_out = frames_out.expanduser() if frames_out else None
    if frames_out and frames_out.resolve().is_relative_to(folder.resolve()):
        raise ValueError("Write the frame report outside the delivery")
    errors: list[float] = []
    pairs = unmatched = authored_only = delivered_only = 0
    first_unmatched = None
    worst: JsonObject | None = None
    digest = hashlib.sha256()
    with _output(frames_out) as file:
        with _comparison(directory, folder, stop=stop) as session:
            for t in times:
                frame = session.frame(t)
                if frame["authored_only"] or frame["delivered_only"]:
                    if first_unmatched is None:
                        first_unmatched = t
                    unmatched += 1
                    authored_only += len(frame["authored_only"])
                    delivered_only += len(frame["delivered_only"])
                if frame["sprite_count"]:
                    pairs += frame["sprite_count"]
                    errors.append(frame["worst_displacement"])
                    if worst is None or frame["worst_displacement"] > worst["worst_displacement"]:
                        worst = frame
                if file is not None:
                    record = (
                        json.dumps(frame, separators=(",", ":"), allow_nan=False) + "\n"
                    ).encode()
                    if file.tell() + len(record) > _MAX_OUTPUT_BYTES:
                        raise ValueError(
                            "Frame report exceeds 64 MiB. Split the checkpoints or omit --frames-out."
                        )
                    file.write(record)
                    digest.update(record)
        errors.sort()
        result: JsonObject = {
            "timeline_manifest_sha256": session.timeline.manifest_sha256,
            "delivery_manifest_sha256": session.delivery_sha256,
            "requested_count": len(at_ms),
            "checked_count": len(times),
            "checkpoints_sha256": hashlib.sha256(
                json.dumps(times, separators=(",", ":")).encode()
            ).hexdigest(),
            "compared_frames": len(errors),
            "matched_pairs": pairs,
            "unmatched_frames": unmatched,
            "first_unmatched_ms": first_unmatched,
            "authored_only_count": authored_only,
            "delivered_only_count": delivered_only,
            "worst_displacement": worst["worst_displacement"] if worst else None,
            "worst_sprite": worst["worst_sprite"] if worst else None,
            "worst_time_ms": worst["time_ms"] if worst else None,
            "median_displacement": median(errors) if errors else None,
            "p95_displacement": errors[math.ceil(0.95 * len(errors)) - 1] if errors else None,
            "frames_out": str(frames_out.resolve()) if frames_out else None,
            "frames_sha256": digest.hexdigest() if frames_out else None,
            "reference": "Compiled timeline and independent storyboard readback",
        }
        _check_stop(stop)
        return result
