"""Locate the built engine bundle before running tests.

If the bundle is missing, stop and print the build command.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
BUNDLE = ROOT / "src" / "beatwright" / "engine" / "bundle.json"


def pytest_configure(config: pytest.Config) -> None:
    """Point the suite at the engine bundle or explain how to build it."""
    if "BEATWRIGHT_ENGINE_BUNDLE" in os.environ:
        return
    if not BUNDLE.is_file():
        raise pytest.UsageError(
            f"Missing native engine bundle at {BUNDLE}.\n"
            "Run `make dev` (or `make native`) before `pytest`."
        )
    os.environ["BEATWRIGHT_ENGINE_BUNDLE"] = str(BUNDLE)
