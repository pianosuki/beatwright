"""Captured project inputs a scene's build function reads."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from beatwright.model.temporal import Instant

type DataValue = bool | int | float | str | tuple[DataValue, ...] | Mapping[str, DataValue] | None


@dataclass(frozen=True, slots=True)
class Cue:
    """Text and timing from the captured project."""

    id: str
    text: str
    onset: Instant
    release: Instant
