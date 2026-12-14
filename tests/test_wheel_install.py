"""Release checks must detect stale installs of a local wheel with the same version."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from zipfile import ZipFile

import pytest


def test_match_installed_payload_to_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    verify = import_module("smoke_wheel").verify_installed_wheel
    wheel = tmp_path / "example-1.0-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        archive.writestr("example/native.so", b"candidate")
        archive.writestr("example-1.0.dist-info/METADATA", b"Version: 1.0")
        archive.writestr("example-1.0.dist-info/RECORD", b"original")
        archive.extractall(tmp_path / "site")

    site = tmp_path / "site"
    (site / "example-1.0.dist-info/RECORD").write_bytes(b"installer updated the file list")
    verify(wheel, site)
    binary = site / "example/native.so"
    binary.write_bytes(b"old build")
    with pytest.raises(ValueError, match=r"differs.*example/native\.so"):
        verify(wheel, site)
    binary.unlink()
    with pytest.raises(ValueError, match=r"Missing.*example/native\.so"):
        verify(wheel, site)
