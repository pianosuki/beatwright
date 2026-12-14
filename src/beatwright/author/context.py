"""Inputs available to an authored scene."""

from __future__ import annotations

from fractions import Fraction
from typing import TYPE_CHECKING, Protocol, Self

from beatwright.model.context import Cue as Cue
from beatwright.model.context import DataValue as DataValue
from beatwright.model.temporal import Instant

if TYPE_CHECKING:
    from beatwright.author import Canvas


class BuildContext(Protocol):
    """Project inputs available to the scene's `build` function."""

    @property
    def canvas(self: Self) -> Canvas:
        """Return the logical canvas shared by the scene and its delivery targets."""
        ...

    @property
    def phrases(self: Self) -> tuple[tuple[Cue, ...], ...]:
        """Return the captured cues grouped by phrase in project order."""
        ...

    def cue(self: Self, cue_id: str) -> Cue:
        """Look up a cue by its stable project ID.

        Raises:
            ValueError: The captured project has no cue with this ID.
        """
        ...

    def offset_beats(self: Self, time: Instant, beats: int | str | Fraction) -> Instant:
        """Move forward or back by written beats across tempo and meter changes."""
        ...

    def asset(self: Self, asset_id: str) -> str:
        """Return a registered image's content reference from its project ID."""
        ...

    def font(self: Self, font_id: str) -> str:
        """Return a registered font's content reference from its project ID."""
        ...

    def data(self: Self, name: str) -> DataValue:
        """Read a declared UTF-8 input. A .json input returns an immutable JSON value.

        Raises:
            FileNotFoundError: The input was absent when the project was captured.
        """
        ...
