"""Measured word rows for cue-linked scenes."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from beatwright.render.typography import layout_direction, text_metrics


@dataclass(frozen=True)
class WordPlacement:
    """The baseline position and extent of one cue in a lyric row."""

    cue_id: str
    x: float
    y: float
    width: float
    height: float
    direction: str = "ltr"


def word_row(
    directory: Path,
    words: list[tuple[str, str]],
    *,
    x: float = 480,
    baseline: float = 300,
    font_size: float = 48,
    max_width: float = 800,
    gap: float = 0.35,
    align: str = "center",
    font: str | None = None,
    outline: float = 0,
    direction: str = "auto",
    language: str | None = None,
    fallback_fonts: tuple[str, ...] = (),
    emphasis: dict[str, float] | None = None,
) -> list[WordPlacement]:
    """Measure words and position them on a shared baseline within the requested width."""
    for name, value in {
        "x": x,
        "baseline": baseline,
        "font_size": font_size,
        "max_width": max_width,
        "gap": gap,
    }.items():
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(f"Invalid layout {name}")
    if font_size <= 0 or max_width <= 0 or gap < 0 or align not in {"left", "center", "right"}:
        raise ValueError(
            "Layout needs positive size/width, nonnegative gap and left/center/right alignment"
        )
    emphasis = emphasis or {}
    if set(emphasis) - {cue_id for cue_id, _ in words}:
        raise ValueError("Layout emphasis refers to an unknown row cue")
    direction = layout_direction(" ".join(text for _, text in words), direction)
    measured = []
    for cue_id, text in words:
        multiplier = emphasis.get(cue_id, 1)
        if (
            type(multiplier) not in (int, float)
            or not math.isfinite(multiplier)
            or not 0 < multiplier <= 4
        ):
            raise ValueError("Emphasis must be greater than zero and at most four")
        metrics = text_metrics(
            directory,
            text,
            font,
            outline,
            direction=direction,
            language=language,
            fallback_fonts=fallback_fonts,
        )
        size = font_size * multiplier
        span = max(metrics["advance"], metrics["left"] + metrics["width"]) - min(0, metrics["left"])
        measured.append((cue_id, metrics, size, span * size))
    total = sum(item[3] for item in measured) + font_size * gap * max(0, len(words) - 1)
    fit = min(1, max_width / total) if total else 1
    width = total * fit
    cursor = x - (width / 2 if align == "center" else width if align == "right" else 0)
    if direction == "rtl":
        cursor += width
    result = []
    for cue_id, metrics, size, span in measured:
        size *= fit
        left = cursor - span * fit if direction == "rtl" else cursor
        result.append(
            WordPlacement(
                cue_id,
                left + (metrics["left"] - min(0, metrics["left"]) + metrics["width"] / 2) * size,
                baseline + (metrics["top"] + metrics["height"] / 2) * size,
                metrics["width"] * size,
                metrics["height"] * size,
                direction,
            )
        )
        cursor += (-1 if direction == "rtl" else 1) * (span * fit + font_size * gap * fit)
    return result
