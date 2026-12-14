"""Verified timeline resources for the browser player."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Self

from beatwright.model import JsonObject
from beatwright.runtime.path_timeline import PathSession
from beatwright.runtime.timeline import TimelineSession


@dataclass
class _TimelinePreview:
    session: TimelineSession | PathSession
    project: JsonObject
    build_id: str
    audio: Path | None
    audio_sha256: str | None
    lease: TemporaryDirectory[str]
    frames: OrderedDict[Fraction, dict[str, object]] = field(default_factory=OrderedDict)

    def close(self: Self) -> None:
        self.session.close()
        self.lease.cleanup()
