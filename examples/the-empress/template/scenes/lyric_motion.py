"""Build lyric motion with one builder per motion family.

A builder uses the motion record and line plan from ``score`` to choose
the motion independently of the line ID.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise

from scenes import score
from scenes.clock import tick_at, tick_ms
from scenes.effects import canvas_x, canvas_y
from scenes.lyric_model import Motion, Phrase, Track, Word

from beatwright.author import Curve, Ease, at_ms, curve, rad, tween

SUPER = 3
DRAW_SCALE = SUPER
EASES = {0: Ease.LINEAR, 4: Ease.OUT_QUAD, 17: Ease.IN_OUT_SINE}


def _track(kind: str, start: int, end: int, *values: float, easing: int = 0) -> Track:
    return Track(kind, int(start), int(end), tuple(round(value, 6) for value in values), easing)


def _tracks(commands: list[Track], kind: str) -> list[Track]:
    return [item for item in commands if item.kind == kind and item.end > item.start]


def _position_curve(commands: list[Track], shift: tuple[float, float]) -> Curve:
    tracks = _tracks(commands, "M")
    first = tracks[0].values
    dx, dy = shift
    return curve(
        (canvas_x(first[0] + dx), canvas_y(first[1] + dy)),
        tuple(
            tween(
                at_ms(item.start),
                at_ms(item.end),
                (canvas_x(item.values[0] + dx), canvas_y(item.values[1] + dy)),
                (
                    canvas_x(item.values[2] + dx)
                    if len(item.values) > 2
                    else canvas_x(item.values[0] + dx),
                    canvas_y(item.values[3] + dy)
                    if len(item.values) > 2
                    else canvas_y(item.values[1] + dy),
                ),
                EASES[item.easing],
            )
            for item in tracks
        ),
    )


def _scale_curve(commands: list[Track], draw_scale: float = DRAW_SCALE) -> Curve:
    """The element scale for a layer of one word's motion.

    A plan ``S`` command gives the start and end of a uniform scale tween.
    Reading those values as an x/y pair squashes the glyphs and makes the
    aspect snap during the tween. ``V`` keeps its pair form.

    Text masks draw at ``draw_scale`` times the plan's scale because the masks
    rasterise larger than the original textures. Image layers such as the
    lights pass 1.0 because the writer already compensates for their halved assets.
    """
    tracks = [item for item in commands if item.kind in {"S", "V"} and item.end > item.start]

    def point(kind: str, values: tuple[float, ...], start: bool) -> tuple[float, float]:
        if kind == "S":
            value = values[0] if start or len(values) < 2 else values[1]
            return value * draw_scale, value * draw_scale
        if start or len(values) < 4:
            return values[0] * draw_scale, values[1] * draw_scale
        return values[2] * draw_scale, values[3] * draw_scale

    if not tracks:
        return curve((draw_scale, draw_scale))
    return curve(
        point(tracks[0].kind, tracks[0].values, True),
        tuple(
            tween(
                at_ms(item.start),
                at_ms(item.end),
                point(item.kind, item.values, True),
                point(item.kind, item.values, False),
                EASES[item.easing],
            )
            for item in tracks
        ),
    )


def _rotation_curve(commands: list[Track]) -> Curve:
    tracks = _tracks(commands, "R")
    if not tracks:
        return curve(rad(0.0))
    return curve(
        rad(tracks[0].values[0]),
        tuple(
            tween(
                at_ms(item.start),
                at_ms(item.end),
                rad(item.values[0]),
                rad(item.values[1] if len(item.values) > 1 else item.values[0]),
                EASES[item.easing],
            )
            for item in tracks
        ),
    )


def _opacity_curve(commands: list[Track], factor: float = 1.0) -> Curve:
    tracks = _tracks(commands, "F")
    return curve(
        tracks[0].values[0] * factor,
        tuple(
            tween(
                at_ms(item.start),
                at_ms(item.end),
                item.values[0] * factor,
                (item.values[1] if len(item.values) > 1 else item.values[0]) * factor,
                EASES[item.easing],
            )
            for item in tracks
        ),
    )


def _property(
    commands: tuple[Track, ...], kind: str, time: int, default: list[float]
) -> list[float]:
    """Sample a reviewed track at an instant, honouring its easing."""
    result = default
    for item in commands:
        if item.kind != kind or time < item.start:
            continue
        progress = (
            min(1.0, (time - item.start) / (item.end - item.start))
            if item.end != item.start
            else 1.0
        )
        if item.easing == 4:
            progress = 1 - (1 - progress) ** 2
        elif item.easing == 17:
            progress = 0.5 - 0.5 * math.cos(math.pi * progress)
        width = len(item.values) // 2
        if width == 0:
            result = list(item.values)
            continue
        result = [
            first + (last - first) * progress
            for first, last in zip(item.values[:width], item.values[width:], strict=True)
        ]
    return result


def _intensity(time: int) -> float:
    """The global lyric opacity envelope at an instant."""
    outro: score.Outro = score.OUTRO
    if time < outro.start_ms:
        return score.NORMAL_OPACITY
    for (first, low), (second, high) in pairwise(outro.envelope):
        if time <= second:
            progress = max(0.0, (time - first) / (second - first))
            return low + (high - low) * progress
    return outro.envelope[-1][1]


def _motion_strength(time: int) -> float:
    """How much of the pre-outro motion still applies, from 1 to 0."""
    outro: score.Outro = score.OUTRO
    return max(
        0.0, min(1.0, (outro.last_attack_ms - time) / (outro.last_attack_ms - outro.start_ms))
    )


def _alpha_commands(start: int, fade: int, end: int, anchors: dict[int, int]) -> list[Track]:
    """Hold the reviewed envelope, then fade to zero."""
    outro: score.Outro = score.OUTRO
    times = {start, fade, end}
    if end >= outro.start_ms:
        times.add(outro.start_ms - 1)
        times.update(
            tick_ms(tick, anchors)
            for tick in range(tick_at(max(start, outro.start_ms)) + 2, tick_at(end), 2)
        )
        times.add(outro.last_attack_ms)
        times.update(at for at, _ in outro.envelope)
    ordered = sorted(time for time in times if start <= time <= end)

    def value(time: int) -> float:
        progress = max(0.0, min(1.0, (time - fade) / (end - fade))) if end != fade else 1.0
        power = outro.final_fade_power if end == outro.lyric_end_ms else 1.0
        release: float = 1 - progress**power
        return _intensity(time) * release

    return [
        _track("F", first, last, value(first), value(last)) for first, last in pairwise(ordered)
    ]


def _tremor(
    cue_id: str,
    layer: str,
    start: int,
    end: int,
    location: Callable[[int, float, float], tuple[float, float]],
    amplitude: float,
    interval: tuple[int, int],
) -> list[Track]:
    """Sample seeded position jitter at random intervals within the supplied bounds."""
    rng = random.Random(f"v3-tremor:{cue_id}:{layer}")
    time, (px, py) = start, location(start, 0.0, 0.0)
    result: list[Track] = []
    while time < end:
        next_time = min(end, time + rng.randint(*interval))
        nx, ny = location(
            next_time, rng.uniform(-amplitude, amplitude), rng.uniform(-amplitude, amplitude)
        )
        result.append(_track("M", time, next_time, px, py, nx, ny))
        time, px, py = next_time, nx, ny
    return result


@dataclass(frozen=True, slots=True)
class _WordMotion:
    """The reviewed inputs a style builder reads for one word layer."""

    word: Word
    phrase: Phrase
    line: score.Line
    params: score.Motion
    layer: str
    start: int
    settle: int
    end: int
    base: float
    weakening: float
    sign: int
    key: str
    interval: tuple[int, int]


def _style_fire(ctx: _WordMotion, commands: list[Track]) -> list[Track]:
    params = ctx.params
    dx, dy = score.LAYER_OFFSETS.get(ctx.layer, (0.0, 0.0))
    amplitude = params.amplitude_front if ctx.layer == "front" else params.amplitude
    commands.append(
        _track(
            "S",
            ctx.start,
            ctx.settle,
            ctx.base * params.scale_words.get(ctx.key, params.entry_scale),
            ctx.base,
            easing=4,
        )
    )
    if ctx.key in params.fall_words:
        collapse = score.COLLAPSE

        def falling(time: int, jx: float, jy: float) -> tuple[float, float]:
            del jy
            progress = (time - ctx.start) / (collapse.exit_start_ms - ctx.start)
            return (
                ctx.word.base_x + dx + jx,
                ctx.word.base_y + dy + collapse.drift_px * progress,
            )

        commands.extend(
            _tremor(
                ctx.word.cue.cue_id,
                ctx.layer,
                ctx.start,
                collapse.exit_start_ms,
                falling,
                amplitude,
                ctx.interval,
            )
        )
        last_x, last_y = commands[-1].values[2:]
        commands.append(
            _track(
                "M",
                collapse.exit_start_ms,
                ctx.end,
                last_x,
                last_y,
                ctx.word.base_x + dx,
                620 + ctx.word.height * ctx.base / 2,
            )
        )
    else:
        tighten = params.tighten

        def rising(time: int, jx: float, jy: float) -> tuple[float, float]:
            progress = (time - ctx.start) / (ctx.end - ctx.start)
            rise = params.rise * progress if ctx.layer.startswith("fire-") else 0.0
            scale = (
                1 - tighten[2] * max(0.0, min(1.0, (time - tighten[0]) / tighten[1]))
                if tighten is not None
                else 1.0
            )
            return (
                ctx.word.base_x + dx * scale + jx,
                ctx.word.base_y + dy * scale + rise + jy,
            )

        commands.extend(
            _tremor(
                ctx.word.cue.cue_id, ctx.layer, ctx.start, ctx.end, rising, amplitude, ctx.interval
            )
        )
    if ctx.layer.startswith("fire-"):
        commands = [item for item in commands if item.kind != "S"]
        commands.append(
            _track(
                "V",
                ctx.start,
                ctx.end,
                ctx.base,
                ctx.base,
                ctx.base * params.spread[0],
                ctx.base * params.spread[1],
            )
        )
        scaled: list[Track] = []
        for item in commands:
            if item.kind != "F":
                scaled.append(item)
                continue
            times = [item.start] * (len(item.values) // 2) + [item.end] * (len(item.values) // 2)
            scaled.append(
                Track(
                    item.kind,
                    item.start,
                    item.end,
                    tuple(
                        round(
                            value * (1 - params.decay * (time - ctx.start) / (ctx.end - ctx.start)),
                            6,
                        )
                        for value, time in zip(item.values, times, strict=True)
                    ),
                    item.easing,
                )
            )
        commands = scaled
    return commands


def _style_outro(ctx: _WordMotion, commands: list[Track]) -> list[Track]:
    commands.extend(
        [
            _track("S", ctx.start, ctx.end, ctx.base, ctx.base),
            _track(
                "M",
                ctx.start,
                ctx.end,
                ctx.word.base_x,
                ctx.word.base_y,
                ctx.word.base_x,
                ctx.word.base_y,
            ),
        ]
    )
    return commands


def _style_crown(ctx: _WordMotion, commands: list[Track]) -> list[Track]:
    commands.extend(
        [
            _track("S", ctx.start, ctx.end, ctx.base, ctx.base * score.motion("crown").exit_scale),
            _track(
                "M",
                ctx.start,
                ctx.end,
                ctx.word.base_x,
                ctx.word.base_y - 3,
                ctx.word.base_x + 3,
                ctx.word.base_y - 33,
            ),
        ]
    )
    commands = [item for item in commands if item.kind != "F"] + [
        _track("F", ctx.start, ctx.end, 0.43, 0)
    ]
    return commands


def _style_chorus1(ctx: _WordMotion, commands: list[Track]) -> list[Track]:
    params = ctx.params
    commands.append(
        _track(
            "S",
            ctx.start,
            ctx.settle,
            ctx.base * (1 + params.entry_scale_gain * ctx.weakening),
            ctx.base,
            easing=4,
        )
    )
    evolution = params.reprise[int(ctx.phrase.section.split()[-1]) - 1]
    amplitude = (params.front if ctx.layer == "front" else params.rear) * evolution
    dx, dy = (0.0, 0.0) if ctx.layer == "front" else params.rear_offset
    if ctx.layer == "ghost":
        dx, dy = -dx * params.ghost_scale, -dy * params.ghost_scale
    dx, dy = dx * evolution, dy * evolution

    def choir(time: int, jx: float, jy: float) -> tuple[float, float]:
        opening = max(0.0, 1 - (time - ctx.start) / params.opening[0]) if params.opening else 0.0
        return (
            ctx.word.base_x
            + dx
            + jx
            - (ctx.word.base_x - 320) * (params.opening[1] if params.opening else 0.0) * opening,
            ctx.word.base_y + dy + jy,
        )

    commands.extend(
        _tremor(ctx.word.cue.cue_id, ctx.layer, ctx.start, ctx.end, choir, amplitude, ctx.interval)
    )
    commands.append(_track("R", ctx.start, ctx.end, ctx.word.angle, ctx.word.angle))
    return commands


def _style_chorus2(ctx: _WordMotion, commands: list[Track]) -> list[Track]:
    params = ctx.params
    commands.extend(
        [
            _track(
                "M",
                ctx.start,
                ctx.settle,
                ctx.word.base_x,
                ctx.word.base_y + params.rise,
                ctx.word.base_x,
                ctx.word.base_y,
                easing=4,
            ),
            _track(
                "M",
                ctx.settle,
                ctx.end,
                ctx.word.base_x,
                ctx.word.base_y,
                ctx.word.base_x,
                ctx.word.base_y - params.rise * 0.6,
                easing=17,
            ),
            _track("S", ctx.start, ctx.settle, ctx.base * params.entry_scale, ctx.base, easing=4),
            _track("S", ctx.settle, ctx.end, ctx.base, ctx.base * params.exit_scale, easing=17),
        ]
    )
    if ctx.word.mode == "carved":
        original = tuple(commands)

        def carved(time: int, jx: float, jy: float) -> tuple[float, float]:
            px, py = _property(original, "M", time, [ctx.word.base_x, ctx.word.base_y])
            return px + jx, py + jy

        commands = [item for item in commands if item.kind != "M"]
        commands.extend(
            _tremor(
                ctx.word.cue.cue_id,
                "lead-end",
                ctx.start,
                ctx.end,
                carved,
                params.carved_amplitude,
                ctx.interval,
            )
        )
    return commands


def _style_verse(ctx: _WordMotion, commands: list[Track]) -> list[Track]:
    params = ctx.params
    commands.extend(
        [
            _track(
                "M",
                ctx.start,
                ctx.settle,
                ctx.word.base_x - ctx.sign * params.travel * 0.3,
                ctx.word.base_y + params.entry_y,
                ctx.word.base_x,
                ctx.word.base_y,
                easing=4,
            ),
            _track("S", ctx.start, ctx.settle, ctx.base * params.entry_scale, ctx.base, easing=4),
            _track(
                "R",
                ctx.start,
                ctx.settle,
                ctx.word.angle + ctx.sign * params.rotation_in,
                ctx.word.angle,
                easing=4,
            ),
        ]
    )
    cut = None
    chase = ctx.line.chase
    if chase is not None and ctx.word.group_index == chase.group:
        cut = next(
            (item.cue.start_ms for item in ctx.phrase.words if item.text == chase.anchor), None
        )
    if (
        chase is not None
        and cut is not None
        and ctx.word.group_index == chase.group
        and ctx.settle < cut < ctx.end
    ):
        (first_x, first_y), (second_x, second_y), (third_x, third_y) = chase.offsets
        after_cut = min(ctx.end, cut + chase.span_ms)
        commands.extend(
            [
                _track(
                    "M",
                    ctx.settle,
                    cut,
                    ctx.word.base_x,
                    ctx.word.base_y,
                    ctx.word.base_x + first_x,
                    ctx.word.base_y + first_y,
                ),
                _track(
                    "M",
                    cut,
                    after_cut,
                    ctx.word.base_x + first_x,
                    ctx.word.base_y + first_y,
                    ctx.word.base_x + second_x,
                    ctx.word.base_y + second_y,
                    easing=17,
                ),
                _track(
                    "M",
                    after_cut,
                    ctx.end,
                    ctx.word.base_x + second_x,
                    ctx.word.base_y + second_y,
                    ctx.word.base_x + third_x,
                    ctx.word.base_y + third_y,
                ),
            ]
        )
    else:
        if params.drift_rule == "center":
            mx = (320 - ctx.word.base_x) * params.drift_ratio
        elif params.drift_rule == "signed":
            mx = ctx.sign * params.drift * params.drift_scale
        else:
            mx = 0.0
        commands.append(
            _track(
                "M",
                ctx.settle,
                ctx.end,
                ctx.word.base_x,
                ctx.word.base_y,
                ctx.word.base_x + mx,
                ctx.word.base_y - params.drift,
                easing=17,
            )
        )
    commands.append(
        _track(
            "R",
            ctx.settle,
            ctx.end,
            ctx.word.angle,
            ctx.word.angle + ctx.sign * params.rotation_out,
            easing=17,
        )
    )
    if params.exit_scale != 1.0:
        commands.append(
            _track("S", ctx.settle, ctx.end, ctx.base, ctx.base * params.exit_scale, easing=17)
        )
    return commands


def _style_stressed(ctx: _WordMotion, commands: list[Track]) -> list[Track]:
    params = ctx.params
    inward = ctx.key in params.inward_words
    rise = ctx.key in params.rise_words
    sinking = ctx.line.settle_dy
    dx = (320 - ctx.word.base_x) * params.inward_ratio if inward else ctx.sign * params.settle_dx
    dy = params.rise_dy if rise else (sinking if sinking is not None else params.settle_dy)
    commands.extend(
        [
            _track(
                "M",
                ctx.start,
                ctx.settle,
                ctx.word.base_x - ctx.sign * params.entry_dx,
                ctx.word.base_y + params.entry_dy,
                ctx.word.base_x,
                ctx.word.base_y,
                easing=4,
            ),
            _track(
                "M",
                ctx.settle,
                ctx.end,
                ctx.word.base_x,
                ctx.word.base_y,
                ctx.word.base_x + dx,
                ctx.word.base_y + dy,
                easing=17,
            ),
            _track(
                "R",
                ctx.start,
                ctx.end,
                ctx.word.angle,
                ctx.word.angle * params.rotation_gain,
                easing=17,
            ),
            _track("S", ctx.start, ctx.settle, ctx.base * params.entry_scale, ctx.base, easing=4),
        ]
    )
    release = params.hold_until_ms if ctx.key in params.hold_words else ctx.settle
    if release > ctx.settle:
        commands.append(_track("S", ctx.settle, release, ctx.base, ctx.base))
    commands.append(
        _track(
            "S",
            max(release, ctx.settle),
            ctx.end,
            ctx.base,
            ctx.base * (params.inward_exit_scale if inward else params.exit_scale),
            easing=17,
        )
    )
    return commands


def _style_bridge(ctx: _WordMotion, commands: list[Track]) -> list[Track]:
    params = ctx.params
    blade = ctx.key in params.blade_words
    commands.extend(
        [
            _track("S", ctx.start, ctx.settle, ctx.base * params.entry_scale, ctx.base, easing=4),
            _track(
                "M",
                ctx.start,
                ctx.settle,
                ctx.word.base_x,
                ctx.word.base_y + params.entry_y,
                ctx.word.base_x,
                ctx.word.base_y,
                easing=4,
            ),
            _track(
                "M",
                ctx.settle,
                ctx.end,
                ctx.word.base_x,
                ctx.word.base_y,
                ctx.word.base_x
                + (params.blade_dx if blade else (320 - ctx.word.base_x) * params.drift_ratio),
                ctx.word.base_y + params.drift_dy,
                easing=17,
            ),
        ]
    )
    return commands


_BUILDERS: dict[str, Callable[[_WordMotion, list[Track]], list[Track]]] = {
    "fire": _style_fire,
    "outro": _style_outro,
    "crown": _style_crown,
    "chorus1": _style_chorus1,
    "chorus2": _style_chorus2,
    "verse": _style_verse,
    "stressed": _style_stressed,
    "bridge": _style_bridge,
}


def _style_builder(ctx: _WordMotion) -> Callable[[_WordMotion, list[Track]], list[Track]]:
    """The builder that owns one word's motion family and layer."""
    if ctx.layer == "crown-outline":
        return _style_crown
    return _BUILDERS[ctx.params.builder]


def _word_commands(
    word: Word,
    phrase: Phrase,
    fade: int,
    end: int,
    layer: str,
    anchors: dict[int, int],
) -> list[Track]:
    """The reviewed motion of one word layer, as storyboard tracks."""
    settings = score.style(word.style)
    start = word.cue.start_ms
    settle = min(fade, tick_ms(word.cue.start_tick + settings.entry_ticks, anchors))
    if not start < settle <= fade < end:
        raise ValueError(f"Word lifetime too short: {word.cue.cue_id}")
    alpha = score.ECHO_ALPHA.get(layer, 1.0)
    commands = [
        Track(
            item.kind,
            item.start,
            item.end,
            tuple(round(value * alpha, 6) for value in item.values),
            item.easing,
        )
        for item in _alpha_commands(start, fade, end, anchors)
    ]
    ctx = _WordMotion(
        word=word,
        phrase=phrase,
        line=score.line(word.line_id),
        params=score.motion(word.physical),
        layer=layer,
        start=start,
        settle=settle,
        end=end,
        base=1 / SUPER,
        weakening=_motion_strength(start),
        sign=-1 if word.group_index % 2 else 1,
        key=word.text.lower(),
        interval=score.TREMOR_INTERVAL,
    )
    return _style_builder(ctx)(ctx, commands)


def _motion(commands: list[Track], start: int, end: int, shift: tuple[float, float]) -> Motion:
    return Motion(
        start,
        end,
        tuple(commands),
        _position_curve(commands, shift),
        _scale_curve(commands),
        _rotation_curve(commands),
        _opacity_curve(commands),
        _scale_curve(commands, draw_scale=1.0),
    )
