"""Build the entry flash, chain links and seeded particle fields.

A ``Texture`` stores the asset reference and native storyboard size. That size
is the decoded pixel size times 9/8.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from itertools import pairwise
from typing import Self, cast

from scenes import score
from scenes.motion import evaluate_position

from beatwright.author import (
    BuildContext,
    Curve,
    Ease,
    Fidelity,
    Image,
    Instant,
    Step,
    Text,
    Transform,
    Tween,
    at_ms,
    curve,
    rad,
    srgb,
    step,
    tween,
)

SCALE = 9 / 8
HERO = Fidelity(0.40, 0.002, motion_budget="per_track")
GENERAL = Fidelity(1.15, 0.002, motion_budget="per_track")


@dataclass(frozen=True, slots=True)
class Texture:
    """A captured texture, its native storyboard size and its design compensation."""

    ref: str
    width: float
    height: float
    visible_width: float
    visible_height: float
    compensation: float = 1.0


def texture(ctx: BuildContext, sizes: dict[str, dict[str, list[float]]], name: str) -> Texture:
    """Resolve a registered texture, its shipped size and its design compensation."""
    record = sizes[name]
    shipped, design, visible = record["shipped"], record["design"], record["visible"]
    return Texture(
        ref=ctx.asset(name),
        width=shipped[0] * SCALE,
        height=shipped[1] * SCALE,
        visible_width=float(visible[0]),
        visible_height=float(visible[1]),
        compensation=design[0] / shipped[0],
    )


def fraction(seed: str) -> float:
    """Deterministic [0, 1) value from a seed string."""
    return int.from_bytes(hashlib.sha256(seed.encode()).digest()[:8], "big") / 2**64


def canvas_x(x: float) -> float:
    """Project an osu! field x coordinate onto the 960-wide canvas."""
    return (x - 320) * SCALE + 480


def canvas_y(y: float) -> float:
    """Project an osu! field y coordinate onto the 540-high canvas."""
    return y * SCALE


@dataclass(frozen=True, slots=True)
class EntryFlash:
    """The canonical double-layered apple flash over the brightened backdrop."""

    start_ms: int
    flash: score.EntryFlash = score.ENTRY_FLASH

    def elements(self: EntryFlash, backdrop: Texture) -> list[Image]:
        """The near and far flash layers over the brightened backdrop."""
        config = self.flash
        t0 = self.start_ms
        layers: list[Image] = []
        for suffix, duration, alpha in (
            ("", config.near_ms, config.near_alpha),
            ("-far", config.far_ms, config.far_alpha),
        ):
            end = t0 + duration
            ramp = min(t0 + config.ramp_ms, end)
            layers.append(
                Image(
                    f"entry-flash{suffix}",
                    (at_ms(t0), at_ms(end)),
                    backdrop.width,
                    backdrop.height,
                    backdrop.ref,
                    transform=Transform(position=(480.0, 270.0)),
                    opacity=curve(
                        0,
                        (
                            tween(at_ms(t0), at_ms(ramp), 0, alpha, Ease.OUT_QUAD),
                            tween(at_ms(ramp), at_ms(end), alpha, 0, Ease.OUT_QUAD),
                        ),
                    ),
                    order=-97,
                )
            )
        return layers


@dataclass(frozen=True, slots=True)
class ChainPassage:
    """Send four lanes of chain links into the frame and scatter them."""

    passage: score.ChainPassage
    chains: score.Chains = score.CHAINS

    def elements(self: ChainPassage, chain_red: Texture, chain_purple: Texture) -> list[Image]:
        """Every link of the passage in its lane and depth order."""
        config = self.chains
        height = float(config.native_size[1])
        scale = config.scale
        spacing = (height - config.overlap_native_px) * scale * SCALE
        result: list[Image] = []
        for lane in config.lanes:
            angle = math.radians(float(lane.angle_degrees))
            down = (-math.sin(angle), math.cos(angle))
            direction = lane.direction
            center = (canvas_x(float(lane.x)), canvas_y(240.0))
            texture = chain_red if lane.asset == "chain-link-red.png" else chain_purple
            for segment in range(config.segments_per_chain):
                along = (segment - (config.segments_per_chain - 1) / 2) * spacing
                target = (center[0] + down[0] * along, center[1] + down[1] * along)
                shoot = float(self.passage.shoot_px) * SCALE
                entry = (
                    target[0] - down[0] * direction * shoot,
                    target[1] - down[1] * direction * shoot,
                )
                first = self.passage.start
                decelerate = self.passage.decelerate
                settle = self.passage.settle
                break_at = self.passage.break_at
                end = self.passage.end
                first_duration = decelerate - first
                easing_duration = settle - decelerate
                constant = shoot * first_duration / (first_duration + easing_duration / 2)
                mid = (
                    entry[0] + down[0] * direction * constant,
                    entry[1] + down[1] * direction * constant,
                )
                conveyor_px = float(self.passage.conveyor_px) * SCALE
                conveyor = (
                    target[0] + down[0] * direction * conveyor_px,
                    target[1] + down[1] * direction * conveyor_px,
                )
                seed = f"v73-chain:{self.passage.name}:{lane.name}:{segment}"
                horizontal = -1 if conveyor[0] < 480 else 1
                vertical = -1 if conveyor[1] < 270 else 1
                finish = (
                    conveyor[0] + horizontal * (360 + 200 * fraction(seed + ":horizontal")) * SCALE,
                    conveyor[1] + vertical * (190 + 170 * fraction(seed + ":vertical")) * SCALE,
                )
                turns = 1.5 + 2.5 * fraction(seed + ":turns")
                spin = angle + (-1 if fraction(seed + ":sign") < 0.5 else 1) * turns * math.tau
                level = round(255 * self.passage.dim)
                color = srgb(f"#{level:02x}{level:02x}{level:02x}")
                is_red = lane.asset == "chain-link-red.png"
                if self.passage.dim_start is not None and self.passage.dim_end is not None:
                    dim_from = self.passage.red_dim_start if is_red else self.passage.dim_start
                    dim_to = self.passage.red_dim_end_time if is_red else break_at
                    assert dim_from is not None and dim_to is not None
                    end_level = round(255 * self.passage.dim_end)
                    dim_colour = srgb(f"#{end_level:02x}{end_level:02x}{end_level:02x}")
                    tint_curve = curve(
                        color,
                        (
                            tween(at_ms(first), at_ms(dim_from), color, color),
                            tween(at_ms(dim_from), at_ms(dim_to), color, dim_colour),
                        ),
                    )
                elif self.passage.spotlights and self.passage.spotlight_dim is not None:
                    low_level = round(255 * self.passage.spotlight_dim)
                    low = srgb(f"#{low_level:02x}{low_level:02x}{low_level:02x}")
                    steps = [
                        tween(at_ms(first), at_ms(self.passage.spotlights[0][0]), color, color)
                    ]
                    for (
                        fade_start,
                        low_start,
                        restore_start,
                        restore_end,
                    ) in self.passage.spotlights:
                        steps.append(tween(at_ms(fade_start), at_ms(low_start), color, low))
                        steps.append(tween(at_ms(restore_start), at_ms(restore_end), low, color))
                    tint_curve = curve(color, tuple(steps))
                else:
                    tint_curve = curve(color, ())
                result.append(
                    Image(
                        f"chain-{self.passage.name}-{lane.name}-{segment}",
                        (at_ms(first), at_ms(end)),
                        texture.width,
                        texture.height,
                        texture.ref,
                        transform=Transform(
                            scale=(scale, scale if segment % 2 == 0 else -scale),
                            position=curve(
                                entry,
                                (
                                    tween(at_ms(first), at_ms(decelerate), entry, mid),
                                    tween(
                                        at_ms(decelerate),
                                        at_ms(settle),
                                        mid,
                                        target,
                                        Ease.OUT_QUAD,
                                    ),
                                    tween(at_ms(settle), at_ms(break_at), target, conveyor),
                                    tween(
                                        at_ms(break_at),
                                        at_ms(end),
                                        conveyor,
                                        finish,
                                        Ease.OUT_QUAD,
                                    ),
                                ),
                            ),
                            rotation=curve(
                                rad(angle),
                                (
                                    tween(at_ms(first), at_ms(break_at), rad(angle), rad(angle)),
                                    tween(
                                        at_ms(break_at),
                                        at_ms(end),
                                        rad(angle),
                                        rad(spin),
                                        Ease.OUT_QUAD,
                                    ),
                                ),
                            ),
                        ),
                        opacity=curve(
                            0,
                            (
                                tween(
                                    at_ms(first),
                                    at_ms(first + 80),
                                    0,
                                    config.opacity,
                                    Ease.OUT_QUAD,
                                ),
                                tween(
                                    at_ms(break_at),
                                    at_ms(end),
                                    config.opacity,
                                    0,
                                    Ease.OUT_QUAD,
                                ),
                            ),
                        ),
                        tint=tint_curve,
                        order=-40,
                    )
                )
        return result


@dataclass(frozen=True, slots=True)
class ParticleField:
    """Seed ambient motes from one texture family with repeatable births."""

    name: str
    start_ms: int
    end_ms: int
    count: int
    texture: Texture
    size_px: float
    rise_px: float
    opacity: float

    def elements(self: ParticleField) -> list[Image]:
        """Every seeded mote in the field."""
        result = []
        for index in range(self.count):
            seed = f"{self.name}:{index}"
            birth = self.start_ms + round((self.end_ms - self.start_ms) * fraction(seed + ":birth"))
            life = 1200 + round(2600 * fraction(seed + ":life"))
            death = min(self.end_ms, birth + life)
            x = 40 + 880 * fraction(seed + ":x")
            y = 40 + 460 * fraction(seed + ":y")
            drift = (fraction(seed + ":dx") - 0.5) * 40
            rise = self.rise_px * (0.6 + 0.8 * fraction(seed + ":rise"))
            result.append(
                Image(
                    f"{self.name}-{index}",
                    (at_ms(birth), at_ms(death)),
                    self.texture.width,
                    self.texture.height,
                    self.texture.ref,
                    transform=Transform(
                        scale=(
                            self.size_px / self.texture.width,
                            self.size_px / self.texture.width,
                        ),
                        position=curve(
                            (x, y),
                            (tween(at_ms(birth), at_ms(death), (x, y), (x + drift, y - rise)),),
                        ),
                        rotation=rad((fraction(seed + ":rot") - 0.5) * 2),
                    ),
                    opacity=curve(
                        0,
                        (
                            tween(at_ms(birth), at_ms(birth + 300), 0, self.opacity),
                            tween(at_ms(death - 500), at_ms(death), self.opacity, 0),
                        ),
                    ),
                    order=-30,
                )
            )
        return result


@dataclass(frozen=True, slots=True)
class TremorOutline:
    """An outline echo that tracks a front word with seeded jitter."""

    amplitude_px: float
    offset_px: tuple[float, float]
    multiplier: float
    seed: str
    label: str
    interval_ms: int = 70

    def elements(self: Self, front: Text, font: str, size: float, ink: object) -> list[Text]:
        """One jittered echo that tracks the front word."""
        start_ms = int(cast("Instant", front.during[0]).resolve())
        end_ms = int(cast("Instant", front.during[1]).resolve())
        times = list(range(start_ms, end_ms, self.interval_ms))
        if not times:
            return []
        segments = [
            tween(
                at_ms(first),
                at_ms(last),
                self.point(front, first),
                self.point(front, last),
            )
            for first, last in pairwise(times)
        ]
        return [
            Text(
                f"{front.id}:tremor:{self.label}",
                front.during,
                text=front.text,
                cue_text_id=front.cue_text_id,
                font=font,
                font_size=size,
                transform=Transform(position=curve(self.point(front, times[0]), tuple(segments))),
                ink=ink,  # type: ignore[arg-type]
                opacity=_scaled_opacity(front.opacity, self.multiplier),
                order=front.order - 1,
            )
        ]

    def point(self: Self, front: Text, time: int) -> tuple[float, float]:
        """The seeded jittered position at one instant."""
        position = front.transform.position
        if isinstance(position, (Tween, Step)):
            position = curve(
                position.from_value if isinstance(position, Tween) else position.value, (position,)
            )
        base = evaluate_position(position, time) if isinstance(position, Curve) else position
        jitter_x = (fraction(f"{self.seed}:{time}:x") * 2 - 1) * self.amplitude_px
        jitter_y = (fraction(f"{self.seed}:{time}:y") * 2 - 1) * self.amplitude_px
        return (
            base[0] + self.offset_px[0] + jitter_x,
            base[1] + self.offset_px[1] + jitter_y,
        )


def _scaled_opacity(value: float | Curve | Tween | Step, factor: float) -> float | Curve:
    """Scale a constant or curved opacity by one multiplier."""
    if isinstance(value, (Tween, Step)):
        value = curve(value.from_value if isinstance(value, Tween) else value.value, (value,))
    if not isinstance(value, Curve):
        return value * factor
    segments: list[Tween | Step] = []
    for segment in value.segments:
        if isinstance(segment, Tween):
            segments.append(
                tween(
                    segment.start,
                    segment.end,
                    cast("float", segment.from_value) * factor,
                    cast("float", segment.to_value) * factor,
                    segment.ease,
                )
            )
        else:
            segments.append(step(segment.at, cast("float", segment.value) * factor))
    return curve(cast("float", value.default) * factor, tuple(segments))
