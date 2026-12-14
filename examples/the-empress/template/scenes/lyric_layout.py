"""Measure the score's lyric rows and place them on the storyboard.

Preparation measures the layout once with the shipped fonts. It sets each word
at three times its design size, fits the row to its reviewed width and saves
the integer result. The scene reads that table, avoiding differences between
rasterisers.

This module defines the family rules. ``score`` supplies the numeric parameters.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from PIL import ImageFont
from scenes import score

SUPER = 3
PAD = SUPER * 4
DEFAULT_EMPHASIS = 1.35


@dataclass(frozen=True, slots=True)
class Texture:
    """A word's font, size, ink and measured box at three times its design size."""

    font: str
    font_size: int
    color: list[int]
    mode: str
    stroke_px: int
    width: int
    height: int
    advance: float
    offset_x: float
    offset_y: float


@dataclass(frozen=True, slots=True)
class Placement:
    """One word's reviewed texture, its centre in field coordinates and its index."""

    cue: dict[str, Any]
    texture: Texture
    x: float
    y: float


@dataclass(frozen=True, slots=True)
class Plan:
    """Rows, motion, style and orientation after resolving a group plan."""

    rows: tuple[score.Row, ...]
    motion: str
    style: str
    angle: float
    stagger: tuple[int, int] | None


class Measurer:
    """PIL metrics for the shipped lyric fonts."""

    def __init__(self: Measurer, fonts: Path) -> None:
        self.fonts = fonts
        self.cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}

    def font(self: Measurer, name: str, size: int) -> ImageFont.FreeTypeFont:
        """The three-times-design font handle for one face and size."""
        key = (name, size)
        if key not in self.cache:
            self.cache[key] = ImageFont.truetype(str(self.fonts / name), size * SUPER)
        return self.cache[key]

    def advance(self: Measurer, name: str, size: int, text: str) -> float:
        """The design-size advance of one word."""
        return self.font(name, size).getlength(text) / SUPER

    def texture(
        self: Measurer, word: str, font: str, size: int, color: list[int], mode: str, stroke_px: int
    ) -> Texture:
        """One word's measured box, advance and texture offset."""
        font_object = self.font(font, size)
        box = font_object.getbbox(word, anchor="ls")
        width = round(box[2] - box[0] + 2 * PAD)
        height = round(box[3] - box[1] + 2 * PAD)
        return Texture(
            font=font,
            font_size=size,
            color=color,
            mode=mode,
            stroke_px=stroke_px,
            width=width,
            height=height,
            advance=font_object.getlength(word) / SUPER,
            offset_x=(box[0] - PAD) / SUPER,
            offset_y=(box[1] - PAD) / SUPER,
        )


def row_layout(
    measurer: Measurer,
    words: list[dict[str, Any]],
    style: str,
    row: score.Row,
    line: score.Line,
    ordinal: int,
) -> list[Placement]:
    """Lay one reviewed row out at three times its design size and centre each word."""
    settings = score.style(style)
    base = row.size or line.size or settings.size
    emphasis = row.emphasis if row.emphasis is not None else line.emphasis or DEFAULT_EMPHASIS
    sizes = [
        round(base * (emphasis if word["word"].lower() in score.EMPHASIS else 1)) for word in words
    ]
    font_name = score.style("verse").font if row.mode == "hollow" else settings.font
    gap = base * 0.5
    width = sum(
        measurer.advance(font_name, size, word["word"])
        for size, word in zip(sizes, words, strict=True)
    ) + gap * (len(words) - 1)
    fit = row.target_width / width if row.target_width else min(1, row.max_width / width)
    sizes = [max(12, math.floor(size * fit)) for size in sizes]
    gap *= fit
    widths = [
        measurer.advance(font_name, size, word["word"])
        for size, word in zip(sizes, words, strict=True)
    ]
    width = sum(widths) + gap * (len(words) - 1)
    cursor = (
        row.center - width / 2
        if row.align == "center"
        else row.center
        if row.align == "left"
        else row.center - width
    )
    result: list[Placement] = []
    for index, (word, size, advance) in enumerate(zip(words, sizes, widths, strict=True)):
        color = row.color or settings.colors[(ordinal + index) % len(settings.colors)]
        texture = measurer.texture(
            word["word"], font_name, size, list(color), row.mode, row.stroke_px
        )
        x = cursor + texture.offset_x + texture.width / SUPER / 2
        y = row.baseline + texture.offset_y + texture.height / SUPER / 2
        result.append(Placement(word, texture, x, y))
        cursor += advance + gap
    return result


def verse_rows(slot: score.Slot, size: int) -> tuple[score.Row, ...]:
    """Split a verse group into two rows when it has at least four words."""
    if size >= 4:
        split = 3 if size == 5 else 2
        return (
            score.Row(
                words=(0, split),
                baseline=slot.baseline - 64,
                center=slot.center,
                align=slot.align,
                max_width=525,
                size=39,
            ),
            score.Row(
                words=(split, None),
                baseline=slot.baseline + 15,
                center=slot.center,
                align=slot.align,
                max_width=530,
                size=65,
            ),
        )
    return (
        score.Row(
            words=(0, None),
            baseline=slot.baseline,
            center=slot.center,
            align=slot.align,
            max_width=550,
            size=57,
        ),
    )


def _slot_index(rule: str, ordinal: int, group_index: int, count: int) -> int:
    if rule == "occurrence" or rule == "thirds":
        return ordinal % count
    if rule == "double_ordinal":
        return (ordinal * 2 + group_index) % count
    raise ValueError(f"Unknown slot rule {rule}")


def _counts(counts: Sequence[int]) -> tuple[tuple[int, int], ...]:
    bounds: list[tuple[int, int]] = []
    start = 0
    for count in counts:
        bounds.append((start, start + count))
        start += count
    return tuple(bounds)


def plan_group(line: score.Line, group_index: int, size: int, ordinal: int) -> Plan:
    """The rows, motion and orientation of one group of one line."""
    explicit = line.plans.get(group_index)
    if explicit is not None:
        rows = explicit.rows
        if explicit.counts is not None:
            if len(explicit.counts) != len(rows):
                raise ValueError(f"Line {line.family} group {group_index} needs {len(rows)} counts")
            rows = tuple(
                replace(row, words=bounds)
                for row, bounds in zip(rows, _counts(explicit.counts), strict=True)
            )
        return Plan(
            rows,
            explicit.motion or line.motion,
            explicit.style or line.family,
            0.0,
            None,
        )
    family = score.family(line.family)
    if family.slot_rule == "none":
        raise ValueError(f"Line {line.family} has no plan for group {group_index}")
    slots = family.slots.get(line.motion) or family.slots[""]
    slot_index = _slot_index(family.slot_rule, ordinal, group_index, len(slots))
    slot = line.slots.get(group_index, slots[slot_index])
    if line.motion:
        motion = line.motion
    elif family.motion:
        motion = family.motion[
            _slot_index(family.slot_rule, ordinal, group_index, len(family.motion))
        ]
    else:
        motion = ""
    if family.rows_rule == "verse":
        rows = verse_rows(slot, size)
    elif family.rows_rule == "counts":
        counts = line.rows[group_index]
        if len(counts) != len(slot.rows):
            raise ValueError(
                f"Line {line.family} group {group_index} needs {len(slot.rows)} counts"
            )
        rows = tuple(
            replace(row, words=bounds)
            for row, bounds in zip(slot.rows, _counts(counts), strict=True)
        )
    else:
        rows = slot.rows
    return Plan(rows, motion, line.family, slot.angle, family.stagger.get(motion))


def place_group(
    measurer: Measurer,
    group: list[dict[str, Any]],
    plan: Plan,
    line: score.Line,
    ordinal: int,
) -> list[Placement]:
    """Place one group's rows, then its stagger and orientation."""
    positions: list[Placement] = []
    for row in plan.rows:
        words = group[slice(*row.words)] if row.words else group
        if not row.anchor:
            positions.extend(
                row_layout(measurer, words, plan.style, row, line, ordinal + len(positions))
            )
            continue
        anchor = row_layout(
            measurer,
            group[-1:],
            plan.style,
            replace(row, words=None, size=None, emphasis=1.0),
            line,
            ordinal + len(group) - 1,
        )
        if len(group) > 1:
            top = min(item.y - item.texture.height / SUPER / 2 for item in anchor)
            rest = replace(
                row,
                words=None,
                baseline=top - 28,
                max_width=row.target_width or row.max_width,
                target_width=None,
            )
            positions.extend(
                row_layout(measurer, group[:-1], plan.style, rest, line, ordinal + len(positions))
            )
        positions.extend(anchor)
    if plan.stagger is not None:
        step, modulus = plan.stagger
        positions = [
            replace(item, y=item.y + (index % modulus - 1) * step)
            for index, item in enumerate(positions)
        ]
    if plan.angle:
        center_x = sum(item.x for item in positions) / len(positions)
        center_y = sum(item.y for item in positions) / len(positions)
        cosine, sine = math.cos(plan.angle), math.sin(plan.angle)
        positions = [
            replace(
                item,
                x=center_x + (item.x - center_x) * cosine - (item.y - center_y) * sine,
                y=center_y + (item.x - center_x) * sine + (item.y - center_y) * cosine,
            )
            for item in positions
        ]
    return positions


def _bounds(line: score.Line, count: int) -> tuple[tuple[int, int], ...]:
    counts = line.groups or (count,)
    if sum(counts) != count:
        raise ValueError(f"Line groups {counts} do not cover {count} words")
    return _counts(counts)


def word_table(
    cues: list[dict[str, Any]],
    phrases: list[dict[str, Any]],
    fonts: Path,
) -> list[dict[str, Any]]:
    """The reviewed layout of every display word, in score order."""
    score.validate()
    measurer = Measurer(fonts)
    by_line: dict[str, list[dict[str, Any]]] = {}
    for cue in cues:
        by_line.setdefault(cue["line_id"], []).append(cue)
    section_ordinals: dict[str, int] = {}
    records: list[dict[str, Any]] = []
    for phrase in phrases:
        line_id = phrase.get("id", phrase["line_id"])
        plan_line = score.line(line_id)
        words = by_line[line_id]
        ordinal = section_ordinals.get(phrase["section"], 0)
        section_ordinals[phrase["section"]] = ordinal + 1
        for group_index, (start, stop) in enumerate(_bounds(plan_line, len(words))):
            group = words[start:stop]
            plan = plan_group(plan_line, group_index, len(group), ordinal)
            for placement in place_group(measurer, group, plan, plan_line, ordinal):
                motion = plan_line.word_motion.get(placement.cue["cue_id"], plan.motion)
                records.append(
                    {
                        "cue_id": placement.cue["cue_id"],
                        "line_id": placement.cue["line_id"],
                        "word": placement.cue["word"],
                        "style": plan.style,
                        "physical": motion,
                        "group_index": group_index,
                        "section": phrase["section"],
                        "font": placement.texture.font,
                        "font_size": placement.texture.font_size,
                        "color": placement.texture.color,
                        "mode": placement.texture.mode,
                        "outline_px": placement.texture.stroke_px,
                        "width": placement.texture.width,
                        "height": placement.texture.height,
                        "base_x": round(placement.x, 6),
                        "base_y": round(placement.y, 6),
                        "x": round(placement.x, 6),
                        "y": round(placement.y, 6),
                        "angle": plan.angle,
                    }
                )
    for record in records:
        dx, dy = score.SHIFTS.get(record["cue_id"], (0, 0))
        record["shift_x"] = dx
        record["shift_y"] = dy
        record["x"] = round(record["x"] + dx, 6)
        record["y"] = round(record["y"] + dy, 6)
    return records
