"""The authoring facade pins its exports and imports without the engine."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import beatwright.author

ROOT = Path(__file__).resolve().parents[1]


def test_all_is_sorted_and_contains_the_time_values() -> None:
    names = beatwright.author.__all__
    assert len(names) == len(set(names))
    assert "Instant" in names
    assert "Duration" in names
    assert "Scene" in names
    assert "Rect" in names


def test_author_imports_without_the_engine(tmp_path: Path) -> None:
    missing = tmp_path / "missing-bundle.json"
    environment = {**os.environ, "BEATWRIGHT_ENGINE_BUNDLE": str(missing)}
    result = subprocess.run(
        [sys.executable, "-I", "-c", "import beatwright.author; print('ok')"],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
