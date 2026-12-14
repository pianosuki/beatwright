"""The Empress lyric score supplies layout, motion and effects for each line.

Add line plans in ``lines.LINES``. The schema uses ``layout_family`` and
``motion_family``. The prepared word table uses ``physical`` for the word's
motion, as expected by the scene and the baseline.
"""

from __future__ import annotations

from scenes.score.layout import FAMILIES
from scenes.score.lines import (
    GHOST_WORDS,
    GOLD_WORDS,
    LIGHT_WORDS_SHAFT,
    LIGHT_WORDS_SWEEP,
    LINES,
    RADIANCE_WORDS,
    SHIFTS,
)
from scenes.score.motion import LAYER_OFFSETS, MOTION
from scenes.score.presentation import (
    ARTWORK,
    BACKGROUND_OPACITY,
    CHAINS,
    COLLAPSE,
    ECHO_ALPHA,
    ECHO_COLOR,
    EMPHASIS,
    ENTRY_FLASH,
    FONTS,
    LIGHTING,
    NORMAL_OPACITY,
    OUTRO,
    STRESSED_OUTLINES,
    STYLES,
    TREMOR_INTERVAL,
    V73,
)
from scenes.score.records import (
    RGB,
    Artwork,
    ChainLane,
    ChainPassage,
    Chains,
    Chase,
    Collapse,
    EntryFlash,
    Family,
    Group,
    Lighting,
    Line,
    Motion,
    Outline,
    Outro,
    Row,
    Slot,
    StressedOutlines,
    Style,
    Timing,
    V73Outlines,
)

__all__ = [
    "ARTWORK",
    "BACKGROUND_OPACITY",
    "CHAINS",
    "COLLAPSE",
    "ECHO_ALPHA",
    "ECHO_COLOR",
    "EMPHASIS",
    "ENTRY_FLASH",
    "FAMILIES",
    "FONTS",
    "GHOST_WORDS",
    "GOLD_WORDS",
    "LAYER_OFFSETS",
    "LIGHTING",
    "LIGHT_WORDS_SHAFT",
    "LIGHT_WORDS_SWEEP",
    "LINES",
    "MOTION",
    "NORMAL_OPACITY",
    "OUTRO",
    "RADIANCE_WORDS",
    "RGB",
    "SHIFTS",
    "STRESSED_OUTLINES",
    "STYLES",
    "TREMOR_INTERVAL",
    "V73",
    "Artwork",
    "ChainLane",
    "ChainPassage",
    "Chains",
    "Chase",
    "Collapse",
    "EntryFlash",
    "Family",
    "Group",
    "Lighting",
    "Line",
    "Motion",
    "Outline",
    "Outro",
    "Row",
    "Slot",
    "StressedOutlines",
    "Style",
    "Timing",
    "V73Outlines",
    "family",
    "line",
    "motion",
    "style",
    "validate",
]


def family(name: str) -> Family:
    """The layout family a line names."""
    return FAMILIES[name]


def motion(name: str) -> Motion:
    """The motion family a line or group names."""
    return MOTION[name]


def style(name: str) -> Style:
    """The section style a family names."""
    return STYLES[name]


def line(line_id: str) -> Line:
    """The reviewed plan for one lyric line."""
    return LINES[line_id]


def validate() -> None:
    """Check every cross-reference the score makes."""
    for name, family_record in FAMILIES.items():
        if family_record.name != name:
            raise ValueError(f"Family {name} is named {family_record.name}")
        for motion_name in family_record.motion:
            if motion_name not in MOTION:
                raise ValueError(f"Family {name} names unknown motion {motion_name}")
        for key, slots in family_record.slots.items():
            if key and key not in MOTION:
                raise ValueError(f"Family {name} names unknown motion {key}")
            if family_record.slot_rule != "none" and not slots:
                raise ValueError(f"Family {name} has a slot rule but no slots")
    for line_id, record in LINES.items():
        if record.family not in FAMILIES:
            raise ValueError(f"Line {line_id} names unknown family {record.family}")
        if record.motion and record.motion not in MOTION:
            raise ValueError(f"Line {line_id} names unknown motion {record.motion}")
        for group in record.plans.values():
            if group.motion and group.motion not in MOTION:
                raise ValueError(f"Line {line_id} names unknown motion {group.motion}")
            if group.style and group.style not in STYLES:
                raise ValueError(f"Line {line_id} names unknown style {group.style}")
        for name in record.word_motion.values():
            if name not in MOTION:
                raise ValueError(f"Line {line_id} names unknown motion {name}")
        if record.family in {"chorus1", "chorus2"} and len(record.rows) != 1:
            raise ValueError(f"Line {line_id} needs one row count")
