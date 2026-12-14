"""Define a frozen dataclass for each part of the reviewed score."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

type RGB = tuple[int, int, int]


@dataclass(frozen=True, slots=True)
class Style:
    """One lyric style with face, em size, palette and entry/exit/exit-hold ticks."""

    font: str
    size: int
    colors: tuple[RGB, ...]
    entry_ticks: int
    exit_ticks: int
    hold_ticks: int = 4
    fade_to_next: bool = False
    echo: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Outro:
    """The outro envelope the lyric fade and the global dimming read."""

    start_ms: int
    last_attack_ms: int
    last_arrival_opacity: float
    envelope: tuple[tuple[int, float], ...]
    final_fade_power: float
    final_phrase_fade_start_ms: int
    lyric_end_ms: int
    end_ms: int


@dataclass(frozen=True, slots=True)
class Lighting:
    """Glyph-masked light parameters shared by every lit word."""

    bloom_opacity: float
    shaft_opacity: float
    sweep_ms: int
    end_color: RGB
    end_shimmer_color: RGB
    tight_outline_opacity: float


@dataclass(frozen=True, slots=True)
class Collapse:
    """Drift, exit window and outline for the bridge's collapse."""

    drift_start_ms: int
    exit_start_ms: int
    end_ms: int
    drift_px: int
    outline_color: RGB
    outline_px: int


@dataclass(frozen=True, slots=True)
class StressedOutlines:
    """The base outline echoes of the stressed lines."""

    words: frozenset[str]
    release_start_ms: int
    expansion: tuple[float, float]
    vertical_travel_px: tuple[float, float]
    sky_scale: tuple[float, float]


@dataclass(frozen=True, slots=True)
class V73Outlines:
    """Seeded tremor outlines that replace or extend a base echo."""

    colors: tuple[RGB, ...]
    opacities: tuple[float, ...]
    amplitude_px: tuple[float, ...]
    interval_ms: int
    offsets: tuple[tuple[float, float], ...]


V73 = V73Outlines(
    colors=((227, 116, 5), (215, 75, 5)),
    opacities=(0.43, 0.29, 0.34, 0.23),
    amplitude_px=(2.2, 2.2, 2.8, 2.8),
    interval_ms=70,
    offsets=((-3, 2), (3, -2), (-5, -3), (5, 3)),
)


@dataclass(frozen=True, slots=True)
class Artwork:
    """The ending layers' envelope and opacity."""

    ending_start_ms: int
    ending_peak_ms: int
    ending_fade_start_ms: int
    ending_context_opacity: float
    ending_expression_opacity: float


@dataclass(frozen=True, slots=True)
class EntryFlash:
    """The apple entry flash's near and far layers."""

    ramp_ms: int
    near_ms: int
    near_alpha: float
    far_ms: int
    far_alpha: float


@dataclass(frozen=True, slots=True)
class ChainLane:
    """Asset, field x, tilt and travel direction for one chain lane."""

    name: str
    asset: str
    x: int
    angle_degrees: int
    direction: int
    depth: str


@dataclass(frozen=True, slots=True)
class ChainPassage:
    """One chain-link passage's timing and travel."""

    name: str
    start: int
    decelerate: int
    settle: int
    break_at: int
    end: int
    shoot_px: int
    conveyor_px: int
    dim: float
    dim_start: int | None = None
    dim_end: float | None = None
    red_dim_start: int | None = None
    red_dim_end_time: int | None = None
    spotlight_dim: float | None = None
    spotlights: tuple[tuple[int, int, int, int], ...] = ()


@dataclass(frozen=True, slots=True)
class Chains:
    """The chain system's shared geometry and its reviewed passages."""

    segments_per_chain: int
    first_tail_segments: int
    native_size: tuple[int, int]
    scale: float
    overlap_native_px: int
    opacity: float
    lanes: tuple[ChainLane, ...]
    passages: tuple[ChainPassage, ...]


@dataclass(frozen=True, slots=True)
class Row:
    """A word slice and reviewed row type for one row in a group.

    ``words`` is a Python slice of the group, so ``(-1, None)`` is its last
    word. ``anchor`` marks an anchor stack. The last word sits at ``baseline``
    and the rest stack above it.
    """

    words: tuple[int, int | None] | None = None
    baseline: float = 0.0
    center: float = 320.0
    align: str = "center"
    max_width: float = 620.0
    size: int | None = None
    mode: str = "face"
    emphasis: float | None = None
    target_width: float | None = None
    color: RGB | None = None
    stroke_px: int = 1
    anchor: bool = False


@dataclass(frozen=True, slots=True)
class Slot:
    """A family's position and any fixed rows for one occurrence slot."""

    baseline: float = 0.0
    center: float = 320.0
    align: str = "center"
    angle: float = 0.0
    rows: tuple[Row, ...] = ()


@dataclass(frozen=True, slots=True)
class Family:
    """Choose the occurrence slots and rows for a layout family.

    ``slot_rule`` picks the slot. ``rows_rule`` uses its rows unchanged, zips them
    with the line's word counts or shapes them according to the verse rule.
    ``slots`` is keyed by motion family, with ``""`` for every motion.
    """

    name: str
    slot_rule: str = "none"
    rows_rule: str = "fixed"
    slots: Mapping[str, tuple[Slot, ...]] = field(default_factory=dict)
    motion: tuple[str, ...] = ()
    stagger: Mapping[str, tuple[int, int]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Timing:
    """A group's reviewed fade window, when the score gates do not decide it."""

    fade_ms: int | None = None
    end_ms: int | None = None
    fade_at_group: int | None = None
    collapse: bool = False


@dataclass(frozen=True, slots=True)
class Outline:
    """Behaviour, base layers and tremor layers for a word's outline echo."""

    behavior: str
    layers: tuple[int, ...] = (0, 1)
    tremor: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class Chase:
    """A group that follows an anchor word's onset with reviewed offsets."""

    anchor: str
    offsets: tuple[tuple[float, float], ...]
    span_ms: int = 444
    group: int = 0


@dataclass(frozen=True, slots=True)
class Group:
    """An explicit plan for one group, overriding the family's slot."""

    rows: tuple[Row, ...] = ()
    motion: str = ""
    style: str = ""
    counts: tuple[int, ...] | None = None


@dataclass(frozen=True, slots=True)
class Line:
    """One lyric line's family, groups and reviewed attachments."""

    family: str
    groups: tuple[int, ...] = ()
    rows: tuple[tuple[int, ...], ...] = ()
    motion: str = ""
    plans: Mapping[int, Group] = field(default_factory=dict)
    slots: Mapping[int, Slot] = field(default_factory=dict)
    timing: Mapping[int, Timing] = field(default_factory=dict)
    outlines: Mapping[str, Outline] = field(default_factory=dict)
    echo: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    echo_words: tuple[str, ...] = ()
    lights: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    word_motion: Mapping[str, str] = field(default_factory=dict)
    size: int | None = None
    emphasis: float | None = None
    chase: Chase | None = None
    settle_dy: float | None = None


@dataclass(frozen=True, slots=True)
class Motion:
    """The builder and reviewed values for one motion family.

    The scale settles from ``entry_scale`` at entry to 1. From the settle point
    it grows from 1 to ``exit_scale`` at the end.
    """

    builder: str
    entry_scale: float = 1.0
    scale_words: Mapping[str, float] = field(default_factory=dict)
    exit_scale: float = 1.0
    entry_scale_gain: float = 0.0
    travel: float = 0.0
    entry_y: float = 0.0
    rotation_in: float = 0.0
    rotation_out: float = 0.0
    drift: float = 0.0
    drift_rule: str = ""
    drift_ratio: float = 0.0
    drift_scale: float = 1.0
    amplitude: float = 3.2
    amplitude_front: float = 1.0
    rise: float = 0.0
    spread: tuple[float, float] = (0.98, 1.18)
    decay: float = 0.45
    fall_words: tuple[str, ...] = ()
    tighten: tuple[int, int, float] | None = None
    echo: tuple[str, ...] = ()
    reprise: tuple[float, ...] = ()
    front: float = 0.0
    rear: float = 0.0
    rear_offset: tuple[float, float] = (0.0, 0.0)
    ghost_scale: float = 1.0
    opening: tuple[int, float] | None = None
    carved_amplitude: float = 0.0
    collapse_outline: bool = False
    inward_ratio: float = 0.06
    inward_words: tuple[str, ...] = ()
    rise_words: tuple[str, ...] = ()
    hold_words: tuple[str, ...] = ()
    hold_until_ms: int = 0
    settle_dx: float = 14.0
    settle_dy: float = 8.0
    rise_dy: float = -24.0
    entry_dx: float = 10.0
    entry_dy: float = 25.0
    rotation_gain: float = 0.5
    inward_exit_scale: float = 0.92
    blade_words: tuple[str, ...] = ()
    blade_dx: float = 25.0
    drift_dy: float = 11.0
