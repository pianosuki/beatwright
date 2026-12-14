"""Read timing and media from different source formats into a common timeline."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, Self

from beatwright.project.clock import TempoChange


@dataclass
class ImportedTimeline:
    """Timing and media references recovered from a source timeline."""

    title: str
    audio_path: Path | None
    background_path: Path | None
    tempo: list[TempoChange]
    markers_ms: list[int] = field(default_factory=list)
    metadata: dict[str, object] = field(default_factory=dict)


class InputAdapter(Protocol):
    """Import a project from another timeline format."""

    id: str

    def read(self: Self, path: Path) -> ImportedTimeline:
        """Read the timing and media needed to create a project."""
        ...
