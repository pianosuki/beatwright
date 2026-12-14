"""A verified timeline is reused only for the same publication identity."""

from __future__ import annotations

from pathlib import Path

from beatwright.runtime.timeline import _verification_marker, _write_verification


def test_verification_marker_round_trips(tmp_path: Path) -> None:
    _write_verification(tmp_path, "abc", (960, 540), {"pages": 1, "warnings": []})
    assert _verification_marker(tmp_path, "abc", (960, 540)) == {
        "pages": 1,
        "warnings": [],
    }
    assert _verification_marker(tmp_path, "def", (960, 540)) is None
    assert _verification_marker(tmp_path, "abc", (1280, 720)) is None
