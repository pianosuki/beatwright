"""Require compiled web assets when building a wheel.

`npm run build` compiles the preview and lyric pages from TypeScript. Without
those assets, a wheel could install and start, then fail to serve either page.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any, Self

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


def _web_files(root: Path) -> ModuleType:
    """Read the shipped asset list from its file without importing the package."""
    source = root / "src" / "beatwright" / "web_files.py"
    spec = importlib.util.spec_from_file_location("_beatwright_web_files", source)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BuildHook(BuildHookInterface):
    """Refuse to build a wheel that is missing a compiled asset."""

    def initialize(self: Self, version: str, build_data: dict[str, Any]) -> None:
        """Check the compiled assets before the wheel is assembled."""
        missing = [
            str(path.relative_to(self.root))
            for path in _web_files(Path(self.root)).generated_assets()
            if not path.is_file()
        ]
        worker = Path(self.root) / "packages" / "alignment-worker"
        if not (worker / "worker.py").is_file():
            raise ValueError("The alignment worker is missing")
        for source in sorted(worker.glob("*.py")):
            build_data["force_include"][str(source)] = f"beatwright/_alignment_worker/{source.name}"
        if missing:
            raise ValueError(
                "Compiled preview assets are missing: "
                + ", ".join(missing)
                + ". Run `make dev` in a checkout, or install a published wheel."
            )
