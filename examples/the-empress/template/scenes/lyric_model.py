"""Records for a lyric word, its cue, line and motion."""

from __future__ import annotations

from dataclasses import dataclass

from beatwright.author import Curve


@dataclass(frozen=True, slots=True)
class Track:
    """The kind, window, endpoints and easing of one reviewed storyboard command."""

    kind: str
    start: int
    end: int
    values: tuple[float, ...]
    easing: int = 0


@dataclass(frozen=True, slots=True)
class Cue:
    """One reviewed display word's gate times."""

    cue_id: str
    start_tick: int
    end_tick: int
    start_ms: int
    end_ms: int


@dataclass(frozen=True, slots=True)
class Word:
    """One reviewed display word with its captured type and layout."""

    cue: Cue
    text_id: str
    line_id: str
    text: str
    style: str
    physical: str
    group_index: int
    section: str
    font: str
    size: int
    color: tuple[int, int, int]
    mode: str
    stroke_px: int
    height: int
    base_x: float
    base_y: float
    shift_x: float
    shift_y: float
    angle: float


@dataclass(frozen=True, slots=True)
class Phrase:
    """A lyric line's reviewed section and its words in score order."""

    line_id: str
    section: str
    words: tuple[Word, ...]


@dataclass(frozen=True, slots=True)
class Motion:
    """One word layer's reviewed tracks, ready to become a native text element."""

    start: int
    end: int
    commands: tuple[Track, ...]
    position: Curve
    scale: Curve
    rotation: Curve
    opacity: Curve
    raw_scale: Curve
