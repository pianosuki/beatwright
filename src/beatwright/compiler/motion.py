"""Pass packed projection samples to the verified Beatwright engine."""

from __future__ import annotations

from functools import cached_property
from types import ModuleType
from typing import Self, cast

from beatwright.runtime.engine import native_module


class MotionSession:
    """Resolve the engine on first use in a single capture or fit."""

    @cached_property
    def _engine(self: Self) -> ModuleType:
        module = native_module()
        if not hasattr(module, "_fit_motion") or not hasattr(module, "_motion_deviates"):
            raise ValueError(
                "Update beatwright-engine to use adaptive sampling or corridor fitting"
            )
        return module

    def fit(self: Self, rows: bytes) -> list[tuple[int, float, float]]:
        """Return source indices and fitted values for one two-axis track."""
        return cast(list[tuple[int, float, float]], self._engine._fit_motion(rows))

    def needs_sample(
        self: Self, start: bytes, end: bytes, probe: bytes, u: float, limit: float
    ) -> bool:
        """Check the four corners of each projected rectangle at fraction u."""
        return bool(self._engine._motion_deviates(start, end, probe, u, limit))
