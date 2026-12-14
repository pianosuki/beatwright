"""Select a texture and motion budget for a feature in Edge of the World."""

from __future__ import annotations

from dataclasses import dataclass
from math import copysign, floor
from typing import TYPE_CHECKING

from film.second import PEAK

from beatwright.targets.osu.visits import SpriteFormat, Tolerance

if TYPE_CHECKING:
    from collections.abc import Mapping

    from beatwright.targets.osu.visits import VisitSummary

_LIGHTS = frozenset(("dot", "star", "qglow", "mist", "coal", "flare"))
_FACADES = frozenset(("east", "west"))


@dataclass(frozen=True, slots=True)
class Style:
    """The texture stem and independent search and serialization controls."""

    texture: str
    tolerance: Tolerance
    output: SpriteFormat


def _texture(source: str, stats: VisitSummary) -> tuple[str, tuple[float, float]]:
    if source == "beam":
        taper = stats.taper / 0.24
        rung = int(copysign(min(3, floor(abs(taper) + 0.5)), taper))
        return f"b{3 + rung}", (256 / 254, 48 / 44 * (1 + 0.24 * abs(rung)))
    if source == "ring":
        source = "small" if stats.mean_width < 160 else "rim" if stats.mean_width > 550 else "ring"
    return source, (1.0, 1.0)


def style(
    scene: int,
    feature: int,
    source: str,
    stats: VisitSummary,
    sizes: Mapping[str, tuple[int, int]],
    *,
    upload: float,
    tolerance: float = 1.48,
) -> Style | None:
    """Budget one complete visit. Short or almost invisible visits can be omitted."""
    if stats.start_ms == stats.end_ms or stats.peak_opacity < 0.043:
        return None
    masonry = scene == 5 and 100000 <= feature < 900000
    fall = scene == 14 and 10000 <= feature < 16000
    line = source == "beam"
    if masonry or fall:
        bound = 1.65 if fall else 3.0 if line else 5.0
        if stats.peak_coverage < bound:
            return None
    if line and stats.mean_width < 1.55:
        return None
    texture, padding = _texture(source, stats)
    lamp = texture in _LIGHTS
    scar = scene == 15 or (scene == 13 and 28000 <= feature < 100000)
    figure = scene in (6, 7, 9) or (scene == 5 and 30000 <= feature < 40000)
    lead = (
        figure
        or scar
        or (scene == 12 and feature >= 20000)
        or (scene == 14 and 28000 <= feature < 100000)
    )
    q = tolerance
    if scene == 2:
        q = 0.50
    elif scar:
        q = 0.36
    elif scene == 3 and 30000 <= feature < 31100:
        q = 0.85
    elif scene == 3 and 1000 <= feature < 1100:
        q = 0.50
    elif lead:
        q = 0.65
    elif masonry:
        q = min(q, 1.45 if stats.mean_width < 32 else 1.15)
    elif scene == 5 and 10000 <= feature < 30000:
        q *= 1.35
    elif scene in (13, 14):
        q *= 1.20
    if stats.mean_opacity < 0.23 and not lead:
        q *= 1.42
    if texture in _FACADES:
        q *= 0.78
    if scene == 2:
        q *= 1.42 if 270000 <= feature < 290000 else 0.62 if feature >= 260000 else 0.94
    if lamp:
        q *= 1.3

    # Preserve the guide, its trail and every one of the 64 sparks on both budgets.
    guide = scene == 3 and feature == 32000
    protected = scene == 3 and (feature == 1140 or 32000 <= feature < 32292)
    if protected:
        q = 0.31 if guide or feature == 1140 else 0.62
    fade = min(0.22, 0.070 * q)
    compact = not protected
    if compact:
        if scene == 2:
            q *= upload * (0.8 if 260000 <= feature < 270000 else 0.98)
        elif figure:
            q *= 1.24
        elif scar:
            q *= upload * 0.85
        elif scene == 5:
            q *= upload * (1.27 if masonry else 1.05)
        else:
            q *= upload * (1.25 if lamp else 1.0)

    # A joint between two strokes needs a smaller error than either stroke
    # would need in isolation. Keep the shared contact through its attack.
    dome = compact and scene == 2 and 9000 <= feature <= 9008
    strings = compact and scene == 8 and feature >= 400
    triangle = compact and scene == 11 and feature >= 10000
    tile = compact and scene in (13, 14) and 1000000 <= feature < 1200000
    rim = compact and scene in (13, 14) and (feature >= 1200000 or feature < 2)
    course = compact and scene == 2 and 9400 <= feature < 9720
    anchored = dome or strings or triangle
    windows: tuple[tuple[int, int, float], ...] = ()
    if course:
        q = 0.52
    if dome:
        q = 0.22
    if strings:
        q, fade = 0.62, 0.025
        if feature < 440:
            at = PEAK.plucks[(feature - 400) // 8]
            windows = ((0, at - 16, 0.94), (at - 16, at + 700, 0.34), (at + 700, 313190, 0.94))
    if triangle:
        q, fade = 0.43, 0.025
        windows = ((0, 192600, 0.66), (192600, 195400, 0.26), (195400, 313190, 0.66))
    if tile:
        q = 1.82 if feature < 1100000 else 2.96
        if scene == 13:
            windows = ((0, 219500, q * 1.66), (231900, 313190, q * 1.20))
    if rim:
        q = 0.20 if feature < 2 else 2.99
    if compact and scene == 8 and 300 <= feature < 350:
        q = 1.65
    relative = (
        0.00006
        if dome
        else 0.0008
        if triangle or strings
        else 0.005
        if tile
        else 0.008
        if guide
        else 0.13
        if lamp
        else 0.006
        if line
        else 0.003
    )
    absolute = 1.30 if tile else 1.55
    tighten = scene != 2 or compact
    trajectory = Tolerance(
        pixels=q,
        opacity=fade,
        width=(absolute, relative),
        height=(0.23, 0.063) if line else (absolute, relative),
        windows=windows,
        coverage=(0.93, 180.0) if compact and masonry and texture in _FACADES else None,
        ellipse=source == "ring",
        tighten=tighten,
        tighten_fade=scene != 2,
        movable=compact and not anchored,
        # Fit before float32 rounding. Measure the error on the serialized commands.
        guard_rounding=False,
        smooth=course or tile or rim or anchored or (compact and scene == 8),
        smooth_height=False,
    )
    output = SpriteFormat(
        texture=sizes[texture],
        padding=padding,
        compact=compact,
        shorten=True,
        trim=compact and not (course or anchored or lead),
    )
    return Style(texture, trajectory, output)
