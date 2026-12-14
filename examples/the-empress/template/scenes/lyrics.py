"""Build the lyric layers from the score and each line's timing."""

from __future__ import annotations

import csv
import io
from collections.abc import Callable
from typing import Any, cast

from scenes import score
from scenes.clock import tick_at, tick_ms
from scenes.effects import Texture
from scenes.lyric_layers import (
    STRESSED_STROKE,
    _echo_layers,
    _echo_type,
    _layers,
    _light,
    _outline_layer,
    _text,
    _v73_outline,
)
from scenes.lyric_model import Cue, Phrase, Word
from scenes.lyric_motion import _motion, _word_commands

from beatwright.author import BuildContext, Image, Text

ECHO_ORDER = 1000
EFFECT_ORDER = 2000
WORD_ORDER = 3000
EFFECT_ABOVE_ORDER = 4000


def load_words(ctx: BuildContext) -> list[Word]:
    """Read the prepared layout table and bind each record to its project cue."""
    records = cast("list[dict[str, Any]]", ctx.data("data/lyric_words.json"))
    cues = [cue for phrase in ctx.phrases for cue in phrase]
    if len(cues) != len(records):
        raise ValueError(
            f"Import the reviewed timing file: {len(cues)} project cues for {len(records)} reviewed words"
        )
    result: list[Word] = []
    for cue, record in zip(cues, records, strict=True):
        if cue.text != record["word"]:
            raise ValueError(f"Project cue {cue.id} differs from reviewed word {record['cue_id']}")
        # Keep exact attacks. Entry lengths and group fades use the nearest map tick.
        start = int(cue.onset.resolve())
        end = int(cue.release.resolve())
        result.append(
            Word(
                text_id=cue.id,
                cue=Cue(
                    cue_id=record["cue_id"],
                    start_tick=tick_at(start),
                    end_tick=tick_at(end),
                    start_ms=start,
                    end_ms=end,
                ),
                line_id=record["line_id"],
                text=record["word"],
                style=record["style"],
                physical=record["physical"],
                group_index=int(record["group_index"]),
                section=record["section"],
                font=record["font"],
                size=int(record["font_size"]),
                color=tuple(record["color"]),
                mode=record["mode"],
                stroke_px=int(record["outline_px"]),
                height=int(record["height"]),
                base_x=float(record["base_x"]),
                base_y=float(record["base_y"]),
                shift_x=float(record["shift_x"]),
                shift_y=float(record["shift_y"]),
                angle=float(record["angle"]),
            )
        )
    return result


def load_lights(ctx: BuildContext) -> dict[str, list[dict[str, Any]]]:
    """The reviewed glyph-masked lights, grouped by display word."""
    result: dict[str, list[dict[str, Any]]] = {}
    records = cast("list[dict[str, Any]]", ctx.data("data/lyric_lights.json"))
    for record in records:
        result.setdefault(record["cue_id"], []).append(dict(record))
    return result


def load_phrases(ctx: BuildContext, words: list[Word]) -> list[Phrase]:
    """Group the layout words into their reviewed lines, in score order."""
    sections = {
        row["line_id"]: row["section"]
        for row in csv.DictReader(io.StringIO(str(ctx.data("data/lyric_phrases.csv"))))
    }
    grouped: dict[str, list[Word]] = {}
    for word in words:
        grouped.setdefault(word.line_id, []).append(word)
    return [
        Phrase(line_id, sections[line_id], tuple(members)) for line_id, members in grouped.items()
    ]


def _groups(phrase: Phrase) -> list[list[Word]]:
    """The reviewed row groups of one line, in order."""
    result: list[list[Word]] = []
    for word in phrase.words:
        if not result or result[-1][0].group_index != word.group_index:
            result.append([word])
        else:
            result[-1].append(word)
    return result


def _timing(
    phrase: Phrase,
    groups: list[list[Word]],
    following_words: list[Word],
    anchors: dict[int, int],
) -> list[tuple[int, int]]:
    """Each group's reviewed fade start and end, from the score's gates."""
    plan = score.line(phrase.line_id)
    result: list[tuple[int, int]] = []
    for index, group in enumerate(groups):
        style = score.style(group[0].style)
        following = groups[index + 1] if index + 1 < len(groups) else following_words
        last = group[-1].cue
        override = plan.timing.get(index)
        if override is not None and override.fade_at_group is not None:
            fade_tick = groups[override.fade_at_group][0].cue.start_tick
        else:
            next_tick = following[0].cue.start_tick if following else tick_at(score.OUTRO.end_ms)
            fade_tick = (
                next_tick
                if style.fade_to_next
                else min(next_tick, max(last.start_tick + 4, last.end_tick + style.hold_ticks))
            )
        fade = tick_ms(fade_tick, anchors)
        end = tick_ms(fade_tick + style.exit_ticks, anchors)
        if override is not None:
            if override.collapse:
                fade, end = score.COLLAPSE.exit_start_ms, score.COLLAPSE.end_ms
            if override.fade_ms is not None:
                fade = override.fade_ms
            if override.end_ms is not None:
                end = override.end_ms
        result.append((fade, end))
    return result


def lyric_elements(
    ctx: BuildContext,
    anchors: dict[int, int],
    tex: Callable[[str], Texture],
) -> list[Image | Text]:
    """Every reviewed lyric layer as native text and image elements."""
    words = load_words(ctx)
    phrases = load_phrases(ctx, words)
    lights = load_lights(ctx)
    elements: list[Image | Text] = []
    echo_order = ECHO_ORDER
    effect_order = EFFECT_ORDER
    above_order = EFFECT_ABOVE_ORDER
    word_order = WORD_ORDER
    for index, phrase in enumerate(phrases):
        plan = score.line(phrase.line_id)
        groups = _groups(phrase)
        following = list(phrases[index + 1].words) if index + 1 < len(phrases) else []
        timings = _timing(phrase, groups, following, anchors)
        for group, (fade, end) in zip(groups, timings, strict=True):
            for word in group:
                front = _motion(
                    _word_commands(word, phrase, fade, end, "front", anchors),
                    word.cue.start_ms,
                    end,
                    (word.shift_x, word.shift_y),
                )
                layers, word_order = _layers(
                    ctx,
                    word,
                    front,
                    word.color,
                    word.mode,
                    word.stroke_px,
                    word_order,
                )
                elements.extend(layers)
                for layer in _echo_layers(word, plan):
                    color, mode, stroke_px = _echo_type(word, layer)
                    echo = _motion(
                        _word_commands(word, phrase, fade, end, layer, anchors),
                        word.cue.start_ms,
                        end,
                        (word.shift_x, word.shift_y),
                    )
                    layers, echo_order = _layers(
                        ctx,
                        word,
                        echo,
                        color,
                        mode,
                        stroke_px,
                        echo_order,
                        suffix=f"{layer}:",
                    )
                    elements.extend(layers)
                if word.style == "chorus2":
                    tight, tight_color = _outline_layer(word, front, 0, "tight", fade, end)
                    elements.append(
                        _text(
                            ctx,
                            word,
                            tight,
                            "tight-outline-0",
                            tight_color,
                            word.stroke_px / word.size,
                            tight.opacity,
                            echo_order,
                        )
                    )
                    echo_order += 1
                    if word.text.lower() in score.RADIANCE_WORDS:
                        radiance, radiance_color = _outline_layer(
                            word, front, 0, "radiance", fade, end
                        )
                        elements.append(
                            _text(
                                ctx,
                                word,
                                radiance,
                                "radiance-outline-0",
                                radiance_color,
                                word.stroke_px / word.size,
                                radiance.opacity,
                                echo_order,
                            )
                        )
                        echo_order += 1
                outline = plan.outlines.get(word.cue.cue_id)
                if outline is not None:
                    for layer_index in outline.layers:
                        echo, color = _outline_layer(
                            word, front, layer_index, outline.behavior, fade, end
                        )
                        elements.append(
                            _text(
                                ctx,
                                word,
                                echo,
                                f"{outline.behavior}-outline-{layer_index}",
                                color,
                                STRESSED_STROKE / word.size,
                                echo.opacity,
                                echo_order,
                            )
                        )
                        echo_order += 1
                    for layer_index in outline.tremor:
                        tremor, color = _v73_outline(front, word, layer_index)
                        elements.append(
                            _text(
                                ctx,
                                word,
                                tremor,
                                f"tremor-outline-{layer_index}",
                                color,
                                STRESSED_STROKE / word.size,
                                tremor.opacity,
                                echo_order,
                            )
                        )
                        echo_order += 1
                for record in lights.get(word.cue.cue_id, ()):
                    if record["above"]:
                        order = above_order
                        above_order += 1
                    else:
                        order = effect_order
                        effect_order += 1
                    elements.append(_light(word, front, fade, record, tex, order))
    return elements
