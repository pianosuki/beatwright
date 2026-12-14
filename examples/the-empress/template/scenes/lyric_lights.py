"""Reviewed glyph-masked lyric lights.

Preparation renders one texture per light band from the word's own glyph mask,
so a light is the word's shape multiplied by a bloom, a shaft or a sweep. The
scene draws the recorded sprites using the attachment table in ``score``.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFilter
from scenes import score
from scenes.lyric_layout import PAD, SUPER, Measurer

SWEEP_BANDS = 11


def light_set(word: dict[str, Any], line: score.Line) -> tuple[str, ...]:
    """The reviewed glyph-masked lights for one display word."""
    lights = line.lights.get(word["cue_id"], ())
    if word["style"] == "chorus2":
        result = ["bloom"]
        if word["word"].lower() in score.LIGHT_WORDS_SWEEP or word["mode"] == "carved":
            result.append("sweep")
        if word["word"].lower() in score.LIGHT_WORDS_SHAFT:
            result.append("shaft")
        return (*result, *lights)
    return lights


def light_color(word: dict[str, Any]) -> tuple[int, int, int]:
    """Use the end colour for a carved word and gold for a fire word."""
    if word["style"] == "chorus2" and word["mode"] == "carved":
        return score.LIGHTING.end_color
    if word["word"].lower() in score.GOLD_WORDS:
        return (248, 168, 48)
    return (192, 121, 245)


def _word_mask(measurer: Measurer, word: dict[str, Any]) -> Image.Image:
    font = measurer.font(word["font"], word["font_size"])
    box = font.getbbox(word["word"], anchor="ls")
    width = round(box[2] - box[0] + 2 * PAD)
    height = round(box[3] - box[1] + 2 * PAD)
    if (width, height) != (word["width"], word["height"]):
        raise ValueError(f"Light mask drifted for {word['cue_id']}")
    mask = Image.new("L", (width, height))
    ImageDraw.Draw(mask).text(
        (PAD - box[0], PAD - box[1]), word["word"], font=font, anchor="ls", fill=255
    )
    return mask


def _record(
    cue: str,
    kind: str,
    texture: str,
    image: Image.Image,
    opacity: float,
    *,
    dx: float = 0,
    dy: float = 0,
    tilt: float = 0.0,
    above: bool = False,
    index: int = 0,
) -> dict[str, Any]:
    return {
        "cue_id": cue,
        "kind": kind,
        "texture": texture,
        "width": image.width,
        "height": image.height,
        "opacity": opacity,
        "dx": dx,
        "dy": dy,
        "tilt": tilt,
        "above": above,
        "index": index,
    }


def _bloom(
    mask: Image.Image, color: tuple[int, int, int], cue: str, destination: Path
) -> dict[str, Any]:
    padding = SUPER * 9
    halo = Image.new("L", (mask.width + 2 * padding, mask.height + 2 * padding))
    halo.paste(mask, (padding, padding))
    halo = halo.filter(ImageFilter.GaussianBlur(SUPER * 3))
    image = Image.new("RGBA", halo.size, (*color, 0))
    image.putalpha(halo)
    name = f"lyric-{cue}-bloom"
    image.save(destination / f"{name}.png", compress_level=1)
    return _record(cue, "bloom", name, image, score.LIGHTING.bloom_opacity)


def _shaft(
    mask: Image.Image, color: tuple[int, int, int], cue: str, destination: Path
) -> list[dict[str, Any]]:
    column = Image.new("RGBA", (240, 270), (*color, 0))
    alpha = Image.new("L", column.size)
    draw = ImageDraw.Draw(alpha)
    for y in range(column.height):
        progress = y / column.height
        half = 6 + 65 * progress
        draw.line(
            (120 - half, y, 120 + half, y), fill=round(210 * math.sin(math.pi * progress)), width=1
        )
    column.putalpha(alpha.filter(ImageFilter.GaussianBlur(12)))
    name = f"lyric-{cue}-shaft"
    column.save(destination / f"{name}.png", compress_level=1)
    records = [_record(cue, "shaft", name, column, score.LIGHTING.shaft_opacity, dy=-28)]
    for side in (-1, 1):
        records.append(
            _record(
                cue,
                "rays",
                name,
                column,
                score.LIGHTING.shaft_opacity * 0.62,
                dx=side * 20,
                dy=-22,
                tilt=side * 0.38,
                index=0 if side < 0 else 1,
            )
        )
    return records


def _sweep(
    mask: Image.Image, word: dict[str, Any], cue: str, destination: Path
) -> list[dict[str, Any]]:
    dark_end = word["style"] == "chorus2" and word["mode"] == "carved"
    shimmer = score.LIGHTING.end_shimmer_color if dark_end else (255, 222, 168)
    records: list[dict[str, Any]] = []
    for index in range(SWEEP_BANDS):
        band = Image.new("L", mask.size)
        draw = ImageDraw.Draw(band)
        center = (-0.18 + 1.36 * index / (SWEEP_BANDS - 1)) * mask.width
        radius = max(12, mask.width * 0.13)
        for x in range(max(0, int(center - radius)), min(mask.width, int(center + radius) + 1)):
            weight = max(0, 1 - abs(x - center) / radius)
            draw.line((x, 0, x, mask.height), fill=round(255 * weight))
        image = Image.new("RGBA", mask.size, (*shimmer, 0))
        image.putalpha(ImageChops.multiply(mask, band))
        name = f"lyric-{cue}-sweep-{index:02d}"
        image.save(destination / f"{name}.png", compress_level=1)
        records.append(_record(cue, "sweep", name, image, 0.70, above=True, index=index))
    return records


def light_records(
    words: list[dict[str, Any]],
    lines: dict[str, score.Line],
    fonts: Path,
    destination: Path,
) -> list[dict[str, Any]]:
    """Render the glyph-masked light textures and describe every light sprite."""
    measurer = Measurer(fonts)
    destination.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    for word in words:
        lights = light_set(word, lines[word["line_id"]])
        if not lights:
            continue
        mask = _word_mask(measurer, word)
        color = light_color(word)
        cue = word["cue_id"]
        if "bloom" in lights:
            records.append(_bloom(mask, color, cue, destination))
        if "shaft" in lights:
            records.extend(_shaft(mask, color, cue, destination))
        if "sweep" in lights:
            records.extend(_sweep(mask, word, cue, destination))
    return records
