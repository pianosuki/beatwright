"""Sample the castle and portrait rigs and simplify their motion tracks.

The backdrop pulses at about 0.51 scale and the portrait at about 0.47.
The portrait stays hidden throughout the solo.

Draw each part's aura, occlusion and the part itself in that order. Draw the
impact pulses over the part and the coloured body lights last.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Self, cast

from scenes.effects import GENERAL, Texture, canvas_x, canvas_y
from scenes.motion import (
    angle_curve,
    keyframe_curve,
    piecewise,
    sample_times,
    scalar_curve,
    simplified_curve,
    uniform_curve,
)

from beatwright.author import Curve, Image, Transform, at_ms

SCALE_TOLERANCE = 0.0005
ROTATION_TOLERANCE = 0.0005
POSITION_TOLERANCE = 0.5
OPACITY_TOLERANCE = 0.002

AURA_ORDER = {"wing_l": -96, "wing_r": -92, "flandre": -88}
OCCLUSION_ORDER = {"wing_l": -95, "wing_r": -91, "flandre": -87}
PORTRAIT_ORDER = {"wing_l": -94, "wing_r": -90, "flandre": -86}
PULSE_ORDER = {"wing_l": -93, "wing_r": -89, "flandre": -85}
LIGHT_ORDER = {"crimson": -84, "purple": -83, "orange": -82}

VIGNETTE_ALPHA = (
    (0, 0.0),
    (14199, 0.0),
    (15977, 0.85),
    (172421, 0.85),
    (174199, 1.0),
    (215088, 1.0),
    (217310, 0.85),
    (259532, 0.85),
    (259754, 0.0),
)


def rotate(x: float, y: float, angle: float) -> tuple[float, float]:
    """Rotate a vector by an angle in radians."""
    return x * math.cos(angle) - y * math.sin(angle), x * math.sin(angle) + y * math.cos(angle)


def window(time: float, start: int, end: int, ramp: int) -> float:
    """A trapezoid envelope with linear ramps at both edges."""
    if time <= start or time >= end:
        return 0.0
    if time < start + ramp:
        return 0.5 - 0.5 * math.cos(math.pi * (time - start) / ramp)
    if time > end - ramp:
        return 0.5 + 0.5 * math.cos(math.pi * (time - (end - ramp)) / ramp)
    return 1.0


@dataclass(frozen=True, slots=True)
class Character:
    """The reviewed character rig and opacity envelopes."""

    world_end_ms: int
    scenery: Mapping[str, Any]
    vignette: Mapping[str, Any]
    body: Mapping[str, Any]
    wings: Mapping[str, Any]
    chorus: Mapping[str, Any]
    presence: tuple[tuple[int, float], ...]
    levels: tuple[tuple[int, float], ...]
    quiet: tuple[tuple[int, int], ...]
    castle_alpha: tuple[tuple[int, float], ...]
    core_source_px: tuple[float, float]
    eye_centers: tuple[tuple[float, float], ...]

    @classmethod
    def load(cls: type[Self], document: Mapping[str, Any]) -> Self:
        """Read the rig from a captured JSON document."""
        return cls(
            world_end_ms=int(document["world_end_ms"]),
            scenery=dict(document["scenery"]),
            vignette=dict(document["vignette"]),
            body=dict(document["body"]),
            wings=dict(document["wings"]),
            chorus=dict(document["chorus"]),
            presence=tuple((int(time), float(value)) for time, value in document["presence"]),
            levels=tuple((int(time), float(value)) for time, value in document["levels"]),
            quiet=tuple((int(start), int(end)) for start, end in document["quiet"]),
            castle_alpha=tuple(
                (int(time), float(value)) for time, value in document["castle_alpha"]
            ),
            core_source_px=(
                float(document["core_source_px"][0]),
                float(document["core_source_px"][1]),
            ),
            eye_centers=tuple(
                (float(center[0]), float(center[1])) for center in document["eye_centers"]
            ),
        )

    def scenery_at(self: Self, time: float) -> tuple[float, float, float, float]:
        """Backdrop position, scale and rotation at one instant."""
        return self._scenery(time, 1.0)

    def vignette_at(self: Self, time: float) -> tuple[float, float, float, float]:
        """Vignette position, scale and rotation at one instant."""
        return self._scenery(time, float(self.vignette["factor"]))

    def _scenery(self: Self, time: float, factor: float) -> tuple[float, float, float, float]:
        active = piecewise(self.scenery["active"], time)
        phase = (time - 14199) / float(self.scenery["phase_divisor_ms"]) * math.tau
        return (
            float(self.scenery["position"][0])
            + float(self.scenery["x_amplitude"]) * math.sin(phase) * active * factor,
            float(self.scenery["position"][1])
            + float(self.scenery["y_amplitude"]) * math.sin(phase * 0.5 + 0.4) * active * factor,
            float(self.scenery["base_scale"])
            + float(self.scenery["scale_amplitude"])
            * (0.5 - 0.5 * math.cos(phase + factor))
            * active,
            float(self.scenery["rotation_amplitude"]) * math.sin(phase * 0.5) * active * factor,
        )

    def chorus_at(self: Self, time: float, leads: bool = False) -> float:
        """The strongest active choir or lead envelope."""
        windows = self.chorus["leads"] if leads else self.chorus["choirs"]
        return max(
            window(time, int(start), int(end), int(self.chorus["ramp_ms"]))
            for start, end in windows
        )

    def body_at(self: Self, time: float) -> tuple[float, float, float, float]:
        """Portrait position, scale and rotation at one instant."""
        active = piecewise(self.body["active"], time)
        phase = (time - 14199) / float(self.body["phase_divisor_ms"]) * math.tau
        weight = float(self.body["weight_base"]) + float(self.body["weight_chorus"]) * max(
            self.chorus_at(time), self.chorus_at(time, True)
        )
        return (
            float(self.body["position"][0])
            + float(self.body["x_amplitude"]) * math.sin(phase * 0.5) * active * weight,
            float(self.body["position"][1])
            - float(self.body["y_amplitude"]) * (0.5 - 0.5 * math.cos(phase)) * active * weight,
            float(self.body["base_scale"])
            + float(self.body["scale_amplitude"])
            * (0.5 - 0.5 * math.cos(phase + float(self.body["scale_phase"])))
            * active,
            float(self.body["rotation_amplitude"])
            * math.sin(phase * 0.5 + float(self.body["rotation_phase"]))
            * active
            * weight,
        )

    def attached(self: Self, time: float, point: tuple[float, float]) -> tuple[float, float]:
        """Place a 1920x1080-relative point on the portrait rig."""
        x, y, scale, rotation = self.body_at(time)
        dx, dy = rotate((point[0] - 960) * scale, (point[1] - 540) * scale, rotation)
        return x + dx, y + dy

    def wing_at(self: Self, name: str, time: float) -> tuple[float, float, float, float]:
        """Wing root position, scale and rotation at one instant."""
        _, _, scale, rotation = self.body_at(time)
        side = -1 if name == "wing_l" else 1
        active = piecewise(self.body["active"], time)
        phase = (time - 14199) / float(self.body["phase_divisor_ms"]) * math.tau
        phase += side * float(self.wings["phase_offset"])
        flex = side * math.radians(float(self.wings["flex_degrees"])) * math.sin(phase) * active
        root = self.wings["roots"][name]
        x, y = self.attached(time, (float(root[0]), float(root[1])))
        dx, dy = rotate(
            (960 - float(root[0])) * scale,
            (540 - float(root[1])) * scale,
            rotation + flex,
        )
        return x + dx, y + dy, scale, rotation + flex

    def presence_at(self: Self, time: float) -> float:
        """The portrait's visibility envelope."""
        return piecewise(self.presence, time)

    def level_at(self: Self, time: float) -> float:
        """The portrait's brightness with the quiet dips applied."""
        value = piecewise(self.levels, time)
        for start, end in self.quiet:
            if start - 333 <= time <= end:
                value *= piecewise(
                    [[start - 333, 1], [start, 0.42], [end - 111, 0.42], [end, 1]], time
                )
        return value

    def castle_alpha_at(self: Self, time: float) -> float:
        """The backdrop's brightness, fully lit through the solo."""
        if 174199 <= time <= 215088:
            return 1.0
        return piecewise(self.castle_alpha, time)

    def body_light_at(self: Self, family: str, time: float) -> float:
        """One coloured portrait light's envelope."""
        pulse = 0.5 + 0.5 * math.sin(
            (time - float(self.chorus["pulse_start_ms"]))
            / float(self.chorus["pulse_period_ms"])
            * math.tau
            + (0.0 if family == "purple" else math.pi)
        )
        choir = (0.12 + 0.20 * pulse) * self.chorus_at(time) if family != "orange" else 0.0
        lead = (0.28 + 0.20 * pulse) * self.chorus_at(time, True) if family != "crimson" else 0.0
        return self.presence_at(time) * (choir + lead)

    def core_point(self: Self, time: float) -> tuple[float, float]:
        """The apple centre placed on the current portrait rig."""
        return self.attached(time, self.core_source_px)

    def transform(
        self: Self,
        start: int,
        end: int,
        value: Callable[[float], tuple[float, float, float, float]],
        anchors: tuple[int, ...] = (),
        step_ms: int = 55,
    ) -> Transform:
        """Sample and simplify one rig transform over a window."""
        times = sample_times(start, end, step_ms, anchors)
        position = simplified_curve(
            start,
            end,
            step_ms,
            anchors,
            lambda instant: (
                canvas_x(value(instant)[0]),
                canvas_y(value(instant)[1]),
            ),
            POSITION_TOLERANCE,
        )
        return Transform(
            position=position,
            scale=uniform_curve(
                scalar_curve(times, lambda instant: value(instant)[2], SCALE_TOLERANCE)
            ),
            rotation=angle_curve(times, lambda instant: value(instant)[3], ROTATION_TOLERANCE),
        )

    def opacity(
        self: Self,
        start: int,
        end: int,
        value: Callable[[float], float],
        tolerance: float = OPACITY_TOLERANCE,
    ) -> Curve:
        """Sample and simplify one opacity envelope over a window."""
        times = sample_times(start, end, 55)
        return scalar_curve(times, value, tolerance)

    def backdrop(self: Self, castle: Texture, vignette: Texture) -> list[Image]:
        """The castle coverage and its vignette."""
        end = self.world_end_ms
        return [
            Image(
                "backdrop",
                (at_ms(0), at_ms(end)),
                castle.width,
                castle.height,
                castle.ref,
                transform=self.transform(0, end, self.scenery_at),
                opacity=self.opacity(0, end, self.castle_alpha_at),
                order=-100,
                fidelity=GENERAL,
            ),
            Image(
                "vignette",
                (at_ms(0), at_ms(end)),
                vignette.width,
                vignette.height,
                vignette.ref,
                transform=self.transform(0, end, self.vignette_at),
                opacity=keyframe_curve(VIGNETTE_ALPHA),
                order=-50,
                fidelity=GENERAL,
            ),
        ]

    def portrait(self: Self, textures: Mapping[str, Texture]) -> list[Image]:
        """Both wings, the body, their black occlusions and the coloured lights."""
        end = self.world_end_ms
        body = self.transform(0, end, self.body_at)
        transforms = {
            "wing_l": self.transform(0, end, lambda instant: self.wing_at("wing_l", instant)),
            "wing_r": self.transform(0, end, lambda instant: self.wing_at("wing_r", instant)),
            "flandre": body,
        }
        result: list[Image] = []
        for name in ("wing_l", "wing_r", "flandre"):
            occlusion = textures[f"{name}-occlusion"]
            multiplier = 1.0 if name == "flandre" else 0.96
            rig = (
                self.body_at
                if name == "flandre"
                else (lambda instant, n=name: self.wing_at(n, instant))
            )
            result.append(
                Image(
                    f"{name}-occlusion",
                    (at_ms(0), at_ms(end)),
                    occlusion.width,
                    occlusion.height,
                    occlusion.ref,
                    transform=transforms[name],
                    opacity=self.opacity(0, end, self.presence_at),
                    order=OCCLUSION_ORDER[name],
                    fidelity=GENERAL,
                )
            )
            result.append(
                Image(
                    f"{name}-return-occlusion",
                    (at_ms(216865), at_ms(216976)),
                    occlusion.width,
                    occlusion.height,
                    occlusion.ref,
                    transform=self.transform(216865, 216976, rig),
                    opacity=1,
                    order=OCCLUSION_ORDER[name],
                    fidelity=GENERAL,
                )
            )
            result.append(
                Image(
                    name,
                    (at_ms(0), at_ms(end)),
                    textures[name].width,
                    textures[name].height,
                    textures[name].ref,
                    transform=transforms[name],
                    opacity=self.opacity(
                        0,
                        end,
                        cast(
                            "Callable[[float], float]",
                            lambda instant, m=multiplier: (
                                self.level_at(instant) * self.presence_at(instant) * m
                            ),
                        ),
                    ),
                    order=PORTRAIT_ORDER[name],
                    fidelity=GENERAL,
                )
            )
        for family in ("crimson", "purple", "orange"):
            layer = textures[f"body-light-{family}"]
            result.append(
                Image(
                    f"body-light-{family}",
                    (at_ms(0), at_ms(end)),
                    layer.width,
                    layer.height,
                    layer.ref,
                    transform=body,
                    opacity=self.opacity(
                        0,
                        end,
                        cast(
                            "Callable[[float], float]",
                            lambda instant, f=family: self.body_light_at(f, instant),
                        ),
                    ),
                    order=LIGHT_ORDER[family],
                    fidelity=GENERAL,
                )
            )
        return result
