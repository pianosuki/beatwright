"""File and cancellation checks shared by timeline readers."""

from __future__ import annotations

import os
import stat
from pathlib import Path


class TimelineCanceled(RuntimeError):
    """A timeline owner stopped verification or sampling."""


def _read_timeline_file(path: Path, size: int, kind: str) -> bytes:
    message = f"Timeline {kind} must be a regular file"
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(message)
    # Check the opened descriptor as well. On POSIX, nonblocking open prevents
    # a concurrent replacement with a named pipe from waiting for a writer.
    flags = os.O_RDONLY
    flags |= getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError(message)
        return source.read(size + 1)
