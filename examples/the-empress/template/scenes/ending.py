"""Draw the black veils that bracket the solo and the final expression.

The dark context and the eyes-and-mouth layer share the portrait rig and the
ending envelope. The context peaks at half opacity and the expression at full
opacity.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Self

from scenes import score
from scenes.character import Character
from scenes.effects import GENERAL, Texture
from scenes.motion import keyframe_curve

from beatwright.author import Image, Transform, at_ms

REVERSALS = ((172421, 174199, 0.87), (215088, 216865, 0.417516))
REVERSAL_ORDER = -49
ENDING_ORDER = -48
ENDING_END = 275532


@dataclass(frozen=True, slots=True)
class ReverseTransitions:
    """The two black veils that bracket the solo."""

    character: Character

    def elements(self: Self, black: Texture) -> list[Image]:
        """One veil per reviewed interval."""
        return [
            Image(
                f"reverse-transition-{start}",
                (at_ms(start), at_ms(end)),
                black.width,
                black.height,
                black.ref,
                transform=Transform(
                    position=(480.0, 270.0),
                    scale=(854.0, 480.0),
                ),
                opacity=keyframe_curve(((start, 0.0), (end - 222, peak), (end, 0.0))),
                order=REVERSAL_ORDER,
                fidelity=GENERAL,
            )
            for start, end, peak in REVERSALS
        ]


@dataclass(frozen=True, slots=True)
class Ending:
    """The dark context and the eyes-and-mouth expression over the portrait."""

    character: Character
    artwork: score.Artwork = score.ARTWORK

    def elements(self: Self, textures: dict[str, Texture]) -> list[Image]:
        """Both ending layers on the portrait rig."""
        config = self.artwork
        start = config.ending_start_ms
        peak = config.ending_peak_ms
        fade = config.ending_fade_start_ms
        envelope = ((start, 0.0), (peak, 1.0), (fade, 1.0), (ENDING_END, 0.0))
        result: list[Image] = []
        for name, maximum in (
            ("ending-context", config.ending_context_opacity),
            ("ending-expression", config.ending_expression_opacity),
        ):
            texture = textures[name]
            result.append(
                Image(
                    name,
                    (at_ms(start), at_ms(ENDING_END)),
                    texture.width,
                    texture.height,
                    texture.ref,
                    transform=self.character.transform(start, ENDING_END, self.character.body_at),
                    opacity=keyframe_curve(
                        tuple((time, value * maximum) for time, value in envelope)
                    ),
                    order=ENDING_ORDER,
                    fidelity=GENERAL,
                )
            )
        return result
