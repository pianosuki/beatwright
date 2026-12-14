"""Build lyric echoes, outlines, glyph lights and text sprites.

One paint produces a stroke ring under a fill. The attachment table in
``score`` assigns echoes, outlines and lights to each word.
"""

from __future__ import annotations

from collections.abc import Callable
from itertools import pairwise
from typing import Any

from scenes import score
from scenes.effects import Texture, fraction
from scenes.lyric_model import Motion, Track, Word
from scenes.lyric_motion import (
    SUPER,
    _motion,
    _opacity_curve,
    _position_curve,
    _property,
    _track,
    _tremor,
)

from beatwright.author import (
    BuildContext,
    Color,
    Curve,
    Image,
    Text,
    Transform,
    at_ms,
    curve,
    rad,
    srgb,
    tween,
)

SCALE = 9 / 8
RASTER_SCALE = 1.5
SHADOW_ALPHA = 0.96
DARK_RING = (9, 3, 12)
STRESSED_STROKE = 2
SKY_LEAD = (8, 14)
SKY_TREMOR = 2.6
SKY_OPACITY = (0.72, 0.58)
SWEEP_LEAD = 111


def ink(color: tuple[int, int, int]) -> Color:
    """The sRGB paint for a reviewed RGB triple."""
    return srgb(f"#{color[0]:02x}{color[1]:02x}{color[2]:02x}")


def _echo_layers(word: Word, line: score.Line) -> list[str]:
    """The reviewed echo layers for one word, in draw order."""
    params = score.motion(word.physical)
    layers = list(params.echo) if params.echo else list(score.style(word.style).echo)
    if word.text.lower() in line.echo_words:
        layers.append("ghost")
    layers.extend(line.echo.get(word.cue.cue_id, ()))
    return layers


def _echo_type(word: Word, layer: str) -> tuple[tuple[int, int, int], str, int]:
    """The echo texture's ink, fill mode and stroke width."""
    params = score.motion(word.physical)
    color = score.ECHO_COLOR.get(layer, word.color)
    mode = (
        "hollow"
        if (word.style == "title" and layer == "ghost") or layer == "crown-outline"
        else "ghost"
        if layer.startswith("fire-")
        else layer
    )
    stroke = word.stroke_px
    if params.collapse_outline:
        color = score.COLLAPSE.outline_color
        stroke = score.COLLAPSE.outline_px
        mode = "outline" if layer == "ghost" else mode
    return color, mode, stroke


def _outline_layer(
    word: Word,
    front: Motion,
    index: int,
    behavior: str,
    fade: int,
    end: int,
) -> tuple[Motion, tuple[int, int, int]]:
    """A reviewed stressed outline that inherits the face's motion."""
    config = score.STRESSED_OUTLINES
    start = front.start
    action = config.release_start_ms if behavior == "release" else start
    color: tuple[int, int, int] = (
        word.color
        if behavior in {"tight", "radiance"}
        else score.STYLES["stressed"].colors[-1 - index]
    )
    transforms = [
        Track(item.kind, item.start, item.end, item.values, item.easing)
        for item in front.commands
        if item.kind in {"M", "S", "R"}
    ]
    if behavior == "tight":
        transforms = [
            Track(
                item.kind,
                item.start,
                item.end,
                tuple(
                    value + (0.65 if position % 2 == 0 else 0.85)
                    for position, value in enumerate(item.values)
                ),
                item.easing,
            )
            if item.kind == "M"
            else item
            for item in transforms
        ]
    elif behavior == "sky":
        x_offset = -2 if index == 0 else 2
        lead = SKY_LEAD[index]

        def sky(time: int, jx: float, jy: float) -> tuple[float, float]:
            px, py = _property(front.commands, "M", time, [word.base_x, word.base_y])
            progress = (time - start) / (end - start)
            return px + x_offset + jx, py - lead * (1 - (1 - progress) ** 2) + jy

        transforms = [item for item in transforms if item.kind in {"S", "R"}]
        transforms.extend(
            _tremor(
                word.cue.cue_id,
                f"sky-outline-{index}",
                start,
                end,
                sky,
                SKY_TREMOR,
                score.TREMOR_INTERVAL,
            )
        )
    elif behavior in {"tremor", "down"}:

        def location(time: int, jx: float, jy: float) -> tuple[float, float]:
            px, py = _property(front.commands, "M", time, [word.base_x, word.base_y])
            if behavior == "tremor":
                return (
                    px + (-3 if index == 0 else 3) + jx,
                    py + (2 if index == 0 else -2) + jy,
                )
            progress = (time - action) / (end - action)
            travel = config.vertical_travel_px[index] * (1 - (1 - progress) ** 2)
            return px, py + travel

        transforms = [item for item in transforms if item.kind != "M"]
        if behavior == "tremor":
            transforms.extend(
                _tremor(
                    word.cue.cue_id,
                    f"{behavior}-outline-{index}",
                    start,
                    end,
                    location,
                    2.2,
                    score.TREMOR_INTERVAL,
                )
            )
        else:
            times = sorted(
                {start, end}
                | set(range(start, end, 28))
                | {
                    boundary
                    for item in front.commands
                    if item.kind == "M"
                    for boundary in (item.start, item.end)
                }
            )
            transforms.extend(
                _track("M", first, last, *location(first, 0, 0), *location(last, 0, 0))
                for first, last in pairwise(times)
            )
    elif behavior in {"release", "radiance"}:
        opening = _property(front.commands, "S", action, [1 / SUPER])[0]
        factor = config.expansion[index] if behavior == "release" else 1.12
        scale_commands = []
        for item in transforms:
            if item.kind == "S" and item.start < action:
                stop = min(action, item.end)
                scale_commands.append(
                    _track(
                        "S",
                        item.start,
                        stop,
                        item.values[0],
                        _property(front.commands, "S", stop, [opening])[0],
                        easing=item.easing,
                    )
                )
        scale_commands.append(_track("S", action, end, opening, opening * factor, easing=4))
        transforms = [item for item in transforms if item.kind != "S"] + scale_commands
    opacity = (
        score.LIGHTING.tight_outline_opacity
        if behavior == "tight"
        else 0.28
        if behavior == "radiance"
        else SKY_OPACITY[index]
        if behavior == "sky"
        else 0.43
        if index == 0
        else 0.29
    )
    times = sorted({start, action, fade, end})

    def alpha(time: int) -> float:
        decay = (
            1
            if behavior in {"tight", "tremor", "sky"}
            else 1 - 0.7 * max(0, (time - action) / (end - action))
        )
        return _property(front.commands, "F", time, [0])[0] * opacity * decay

    fades = [_track("F", first, last, alpha(first), alpha(last)) for first, last in pairwise(times)]
    return _motion(fades + transforms, start, end, (word.shift_x, word.shift_y)), color


def _v73_outline(front: Motion, word: Word, index: int) -> tuple[Motion, tuple[int, int, int]]:
    """Build a seeded tremor outline for a stressed word."""
    config = score.V73
    amplitude = config.amplitude_px[index]
    offset = config.offsets[index]
    times = {front.start, front.end}
    times.update(range(front.start, front.end, config.interval_ms))
    times.update(
        boundary
        for item in front.commands
        if item.kind == "M"
        for boundary in (item.start, item.end)
    )

    def point(time: int) -> tuple[float, float]:
        px, py = _property(front.commands, "M", time, [word.base_x, word.base_y])
        jx = (fraction(f"v73-lyric:{word.cue.cue_id}:{index}:{time}:x") * 2 - 1) * amplitude
        jy = (fraction(f"v73-lyric:{word.cue.cue_id}:{index}:{time}:y") * 2 - 1) * amplitude
        return px + offset[0] + jx, py + offset[1] + jy

    ordered = sorted(times)
    transforms = [
        Track(item.kind, item.start, item.end, item.values, item.easing)
        for item in front.commands
        if item.kind in {"R", "S"}
    ] + [_track("M", first, last, *point(first), *point(last)) for first, last in pairwise(ordered)]
    opacity = config.opacities[index]
    fades = [
        Track(
            "F",
            item.start,
            item.end,
            tuple(round(value * opacity, 6) for value in item.values),
            item.easing,
        )
        for item in front.commands
        if item.kind == "F"
    ]
    return (
        _motion(fades + transforms, front.start, front.end, (word.shift_x, word.shift_y)),
        config.colors[index % 2],
    )


def _light_opacity(
    front: Motion,
    opacity: float,
    envelope: list[tuple[int, float]] | None,
    start: int,
    end: int,
) -> Curve:
    """Scale the face fade by the light's envelope to get its reviewed opacity."""

    def strength(time: int) -> float:
        if envelope is None:
            return 1.0
        if time <= envelope[0][0] or time >= envelope[-1][0]:
            return envelope[0][1] if time <= envelope[0][0] else envelope[-1][1]
        for (first, low), (second, high) in pairwise(envelope):
            if first <= time <= second:
                return low + (high - low) * (time - first) / (second - first)
        return envelope[-1][1]

    times = {start, end}
    times.update(
        boundary
        for item in front.commands
        if item.kind == "F"
        for boundary in (item.start, item.end)
    )
    if envelope is not None:
        times.update(at for at, _ in envelope)
    ordered = sorted(time for time in times if start <= time <= end)
    values = [
        (_property(front.commands, "F", time, [0])[0]) * opacity * strength(time)
        for time in ordered
    ]
    return curve(
        values[0],
        tuple(
            tween(
                at_ms(ordered[index]), at_ms(ordered[index + 1]), values[index], values[index + 1]
            )
            for index in range(len(ordered) - 1)
        ),
    )


def _light(
    word: Word,
    front: Motion,
    fade: int,
    record: dict[str, Any],
    tex: Callable[[str], Texture],
    order: int,
) -> Image:
    """One reviewed glyph-masked light layer over the word's motion."""
    texture = tex(record["texture"])
    start, end = front.start, front.end
    kind = record["kind"]
    envelope: list[tuple[int, float]] | None = None
    if kind == "sweep":
        sweep_start = min(fade - SWEEP_LEAD, start + SWEEP_LEAD)
        sweep_end = min(fade, sweep_start + score.LIGHTING.sweep_ms)
        step = (sweep_end - sweep_start) / 10
        peak = round(sweep_start + int(record["index"]) * step)
        envelope = [
            (max(start, round(peak - step)), 0.0),
            (peak, 1.0),
            (min(end, round(peak + step)), 0.0),
        ]
    elif kind == "rays":
        envelope = [(start, 0.4), (min(end, start + 444), 1.0), (end, 0.0)]
    dx = float(record["dx"])
    dy = float(record["dy"])
    tilt = float(record["tilt"])
    position = _position_curve(list(front.commands), (word.shift_x + dx, word.shift_y + dy))
    rotation = (
        curve(rad(tilt), (tween(at_ms(start), at_ms(end), rad(tilt), rad(tilt * 0.7)),))
        if tilt
        else front.rotation
    )
    return Image(
        f"{word.cue.cue_id}:{kind}-{record['index']}",
        (at_ms(start), at_ms(end)),
        texture.width,
        texture.height,
        texture.ref,
        transform=Transform(position=position, scale=front.raw_scale, rotation=rotation),
        opacity=_light_opacity(front, float(record["opacity"]), envelope, start, end),
        order=order,
    )


def _text(
    ctx: BuildContext,
    word: Word,
    motion: Motion,
    suffix: str,
    color: tuple[int, int, int],
    outline: float,
    opacity: Curve,
    order: int,
) -> Text:
    """One native text layer with the word's reviewed motion and paint."""
    return Text(
        f"{word.cue.cue_id}:{suffix}",
        (at_ms(motion.start), at_ms(motion.end)),
        cue_text_id=word.text_id,
        font=ctx.font(score.FONTS[word.font]),
        font_size=word.size * SCALE,
        transform=Transform(
            position=motion.position,
            scale=motion.scale,
            rotation=motion.rotation,
        ),
        ink=ink(color),
        opacity=opacity,
        order=order,
        outline=outline,
        density="native",
        raster_scale=RASTER_SCALE,
    )


def _layers(
    ctx: BuildContext,
    word: Word,
    motion: Motion,
    color: tuple[int, int, int],
    mode: str,
    stroke_px: int,
    order: int,
    suffix: str = "",
) -> tuple[list[Text], int]:
    """Draw a stroke ring with an optional fill over it for one paint."""
    # Express the round(1.5 x stroke_px) px band as a fraction of the 1.5x-font-size em.
    outline = stroke_px * RASTER_SCALE * 2 / (3 * word.size)
    if mode in {"hollow", "outline"}:
        return [
            _text(ctx, word, motion, f"{suffix}face", color, outline, motion.opacity, order)
        ], order + 1
    ring = color if mode in {"silhouette", "carved"} else DARK_RING
    fill: tuple[int, int, int] = (
        (round(color[0] * 0.24), round(color[1] * 0.24), round(color[2] * 0.24))
        if mode == "silhouette"
        else (12, 5, 14)
        if mode == "carved"
        else color
    )
    return [
        _text(
            ctx,
            word,
            motion,
            f"{suffix}ring",
            ring,
            outline,
            _opacity_curve(list(motion.commands), SHADOW_ALPHA),
            order,
        ),
        _text(ctx, word, motion, f"{suffix}face", fill, 0.0, motion.opacity, order + 1),
    ], order + 2
