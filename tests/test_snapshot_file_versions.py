"""Verify each read against the file identity captured before it."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from pytest import MonkeyPatch

import beatwright.compiler.snapshot as snapshots


def metadata(info: os.stat_result | SimpleNamespace, **changes: int) -> SimpleNamespace:
    fields = {
        name: getattr(info, name)
        for name in ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
    }
    return SimpleNamespace(**(fields | changes))


def test_posix_opening_comparison_retains_ctime(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    path = tmp_path / "source.py"
    path.write_bytes(b"unchanged")
    info = path.lstat()
    calls = 0

    def fstat(fd: int) -> SimpleNamespace:
        nonlocal calls
        calls += 1
        return metadata(os.fstat(fd), st_ctime_ns=info.st_ctime_ns + 1)

    monkeypatch.setattr(
        snapshots,
        "os",
        SimpleNamespace(
            name="posix",
            O_RDONLY=os.O_RDONLY,
            O_BINARY=getattr(os, "O_BINARY", 0),
            O_NOFOLLOW=getattr(os, "O_NOFOLLOW", 0),
            O_NONBLOCK=getattr(os, "O_NONBLOCK", 0),
            open=os.open,
            fdopen=os.fdopen,
            fstat=fstat,
        ),
    )
    with pytest.raises(snapshots._InputChanged):
        snapshots._file_bytes(tmp_path, path.name, info, 100)
    assert calls == 1
