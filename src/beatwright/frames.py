"""Inspect compiled timeline frames from Python."""

from __future__ import annotations

import re
from fractions import Fraction
from pathlib import Path
from threading import Lock
from typing import Self

from beatwright.model import JsonObject
from beatwright.runtime.path_timeline import KIND, PathSession, read_manifest
from beatwright.runtime.timeline import TimelineSession

__all__ = ["TimelineChangedError", "TimelineReader", "open_timeline"]


class TimelineChangedError(ValueError):
    """The pinned manifest changed. Reopen the reader for the current timeline."""


def _manifest_identity(path: Path) -> tuple[int, int, int, int, int]:
    info = path.lstat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


class TimelineReader:
    """Read frames from one compiled timeline using a shared index and page cache."""

    def __init__(self: Self, directory: Path, *, expected_sha256: str | None = None) -> None:
        if expected_sha256 is not None and (
            type(expected_sha256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", expected_sha256) is None
        ):
            raise ValueError("expected_sha256 must be a lowercase SHA-256 digest")

        directory = directory.absolute()
        self._manifest = directory / "manifest.json"
        self._identity = _manifest_identity(self._manifest)
        self._lock = Lock()
        self._session: TimelineSession | PathSession | None = None
        try:
            digest, manifest = read_manifest(directory)
            self._check_generation()
            if expected_sha256 is not None and digest != expected_sha256:
                raise TimelineChangedError(
                    "Timeline manifest changed from the expected SHA-256. "
                    "Reopen the timeline with its current SHA-256."
                )
            session_type = PathSession if manifest.get("kind") == KIND else TimelineSession
            self._session = session_type(directory, expected_sha256=digest)
        except Exception:
            self._check_generation()
            raise
        try:
            self._check_generation()
        except BaseException:
            self.close()
            raise
        self._manifest_sha256 = digest

    @property
    def manifest_sha256(self: Self) -> str:
        """Return the lowercase SHA-256 of the manifest pinned at open time."""
        return self._manifest_sha256

    def _check_generation(self: Self) -> None:
        # A rebuild replaces the manifest. Check timestamps too for in-place edits.
        try:
            if _manifest_identity(self._manifest) == self._identity:
                return
        except FileNotFoundError, NotADirectoryError:
            pass
        raise TimelineChangedError(
            "Timeline manifest changed. Reopen the timeline reader."
        ) from None

    def sample(self: Self, time_ms: int | Fraction) -> JsonObject:
        """Return the same frame data as `beatwright timeline frame` at an exact time in milliseconds.

        Raises:
            TypeError: Pass the time as an int or Fraction.
            ValueError: The reader is closed or the numerator or denominator exceeds 4096 bits.
            TimelineChangedError: The pinned manifest changed or disappeared.
        """
        if type(time_ms) not in (int, Fraction):
            raise TypeError("time_ms must be an int or Fraction")
        if max(time_ms.numerator.bit_length(), time_ms.denominator.bit_length()) > 4096:
            raise ValueError("Frame time exceeds exact query limit")
        with self._lock:
            session = self._session
            if session is None:
                raise ValueError("Timeline reader is closed")
            self._check_generation()
            try:
                if isinstance(session, PathSession):
                    frame = session.inspect(time_ms)
                else:
                    frame = session.sample(time_ms)
            except Exception:
                self._check_generation()
                raise
            self._check_generation()
            return frame

    def close(self: Self) -> None:
        """Release cached pages and native plans. Calling again is safe."""
        with self._lock:
            if self._session is not None:
                session, self._session = self._session, None
                session.close()

    def __enter__(self: Self) -> Self:
        return self

    def __exit__(self: Self, *_exc: object) -> None:
        self.close()


def open_timeline(directory: Path, *, expected_sha256: str | None = None) -> TimelineReader:
    """Open a compiled timeline folder, optionally requiring its manifest SHA-256.

    Use the reader as a context manager or call ``close()`` when finished.

    Raises:
        TimelineChangedError: The manifest changed while opening or differs from the expected hash.
    """
    return TimelineReader(directory, expected_sha256=expected_sha256)
