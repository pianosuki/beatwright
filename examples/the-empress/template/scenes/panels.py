"""Sixteen backdrop crops on the V6 solo rig form the fractured castle.

Each panel is a source-registered crop of the backdrop. The V6 rig drives it
through twenty-four states, including shear, a suspended fan and lift. The panels
compress, spread in three bands and re-register in stages. Camera registration
keeps them attached to the castle throughout.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any, Self, cast

from scenes.character import Character, rotate
from scenes.effects import HERO, Texture, canvas_x, canvas_y
from scenes.motion import (
    angle_curve,
    keyframe_curve,
    piecewise,
    sample_times,
    scalar_curve,
    simplified_curve,
    simplified_vec2,
)

from beatwright.author import Image, Transform, at_ms

FRACTURE = 188421
RETURN = 216865
ORBIT_START = 209754
ORBIT_END = 215088
SOLO_CHORDS = (
    188421,
    190199,
    191976,
    193754,
    195532,
    197310,
    199088,
    200865,
    202643,
    204421,
    206199,
    207976,
    209754,
    211532,
    213310,
)
EDGE_BASE = (
    (188421, 0.0),
    (188650, 0.25),
    (193754, 0.52),
    (195532, 0.40),
    (202643, 0.35),
    (206199, 0.60),
    (207976, 1.0),
    (208421, 0.62),
    (209754, 0.62),
    (215088, 0.62),
    (216199, 0.12),
    (216865, 0.0),
)
HOLD = (
    (195532, 0.0),
    (196000, 1.0),
    (202643, 0.0),
    (209754, 0.0),
    (210000, 1.0),
    (214900, 1.0),
    (215088, 0.0),
)
PANEL_OPACITY = ((188421, 1.0), (216310, 1.0), (216865, 0.0))
EDGE_ACCENT = 0.34
EDGE_ACCENT_MS = 360
PULSE_MS = (540, 620)
PULSE_RAMP_MS = (290, 350)
PULSE_GROWTH = (0.035, 0.023)
PULSE_ALPHA = (0.23, 0.16)


@dataclass(frozen=True, slots=True)
class Panel:
    """One registered backdrop crop."""

    id: int
    depth: int
    center: tuple[float, float]
    family: str

    @classmethod
    def load(cls: type[Self], record: Mapping[str, Any]) -> Self:
        """Read one panel record."""
        return cls(
            id=int(record["id"]),
            depth=int(record["depth"]),
            center=(float(record["center"][0]), float(record["center"][1])),
            family=str(record["family"]),
        )


def states(panel: Panel) -> tuple[tuple[int, tuple[float, float, float, float, float]], ...]:
    """The twenty-four rig states for one panel."""
    depth = panel.depth
    cx, cy = panel.center
    side = -1 if cx < 960 else 1
    family = -1 if panel.family == "purple" else 1
    horizontal = (cx - 960) * 0.51
    vertical = (cy - 540) * 0.51
    reach = (0.65, 1.0, 1.4)[depth]
    return (
        (188421, (0, 0, 1, 1, 0)),
        (188700, (side * 12, family * 9, 1, 1, family * 0.025)),
        (190199, (side * 23, family * 14, 1, 1, family * 0.045)),
        (190330, (side * 44 * reach, family * 23, 1.015, 0.98, family * 0.075)),
        (191976, (side * 50 * reach, family * 28, 1.025, 0.98, family * 0.08)),
        (192110, (side * 72 * reach, family * 39, 1.04, 0.96, family * 0.12)),
        (193754, (side * 88 * reach, -vertical * 0.18 + family * 36, 1.06, 0.92, family * 0.15)),
        (193920, (side * 112 * reach, -vertical * 0.22 + family * 52, 1.07, 0.91, family * 0.20)),
        (195532, (side * 100 * reach, 35 - vertical * 0.30, 1.01, 0.86, family * 0.18)),
        (197310, (-horizontal * 0.12 + side * 68, 95 - vertical * 0.55, 0.93, 0.73, side * 0.23)),
        (199088, (-horizontal * 0.20 + side * 51, 142 - vertical * 0.70, 0.86, 0.64, side * 0.27)),
        (200865, (-horizontal * 0.26 + side * 38, 168 - vertical * 0.83, 0.80, 0.56, side * 0.30)),
        (202643, (-horizontal * 0.30 + side * 32, 183 - vertical * 0.94, 0.76, 0.52, side * 0.33)),
        (204421, (-horizontal * 0.48, 105 - vertical * 0.60, 0.72, 0.76, -side * 0.20)),
        (206199, (-horizontal * 0.66, 12 - vertical * 0.27, 0.68, 1.06, -side * 0.38)),
        (207500, (-horizontal * 0.82, -58 - vertical * 0.22, 0.56, 1.22, -side * 0.58)),
        (207976, (-horizontal * 0.86, -65 - vertical * 0.25, 0.52, 1.26, -side * 0.63)),
        (
            208110,
            (
                side * (105, 235, 580)[depth],
                -150 - vertical * 0.30,
                (1.0, 1.17, 1.85)[depth],
                (0.96, 1.08, 1.65)[depth],
                side * (0.12, 0.35, 0.72)[depth],
            ),
        ),
        (
            208865,
            (
                side * (112, 260, 650)[depth],
                -135 - vertical * 0.30,
                (1.0, 1.13, 1.85)[depth],
                (0.95, 1.04, 1.65)[depth],
                side * (0.15, 0.39, 0.85)[depth],
            ),
        ),
        (
            209754,
            (
                side * (115, 265, 660)[depth],
                -120 - vertical * 0.30,
                (1.0, 1.13, 1.85)[depth],
                (0.95, 1.04, 1.65)[depth],
                side * (0.16, 0.40, 0.87)[depth],
            ),
        ),
        (
            215088,
            (
                side * (115, 265, 660)[depth],
                -120 - vertical * 0.30,
                (1.0, 1.13, 1.85)[depth],
                (0.95, 1.04, 1.65)[depth],
                side * (0.16, 0.40, 0.87)[depth],
            ),
        ),
        (
            215255 + depth * 135,
            (side * (88, 180, 320)[depth], -75 - vertical * 0.16, 0.92, 0.95, -side * 0.14),
        ),
        (215660 + depth * 120, (side * 15, -20, 0.99, 1, -side * 0.04)),
        (216199, (0, 0, 1, 1, 0)),
        (216865, (0, 0, 1, 1, 0)),
    )


@dataclass(frozen=True, slots=True)
class CastlePanels:
    """The sixteen panels and their black backing and edge glow."""

    panels: tuple[Panel, ...]
    character: Character

    @classmethod
    def load(cls: type[Self], records: list[Mapping[str, Any]], character: Character) -> Self:
        """Read the panel records from the captured JSON document."""
        return cls(tuple(Panel.load(record) for record in records), character)

    def registration(self: Self, panel: Panel, time: float) -> tuple[float, float, float, float]:
        """Place the panel centre on the current camera."""
        x, y, scale, rotation = self.character.scenery_at(time)
        dx, dy = rotate((panel.center[0] - 960) * scale, (panel.center[1] - 540) * scale, rotation)
        return x + dx, y + dy, scale, rotation

    def pose(self: Self, panel: Panel, time: float) -> tuple[float, float, float, float, float]:
        """The panel's centre, two-axis scale and rotation at one instant."""
        return self.orbit(panel, time, self._table_pose(panel, time))

    def orbit(
        self: Self,
        panel: Panel,
        time: float,
        pose: tuple[float, float, float, float, float],
    ) -> tuple[float, float, float, float, float]:
        """Sweep every panel one full turn around the centre during the orbit."""
        if not ORBIT_START < time < ORBIT_END:
            return pose
        progress = (time - ORBIT_START) / (ORBIT_END - ORBIT_START)
        eased = 0.5 - 0.5 * math.cos(math.pi * progress)
        first = self._table_pose(panel, ORBIT_START)
        last = self._table_pose(panel, ORBIT_END)
        initial = math.atan2((first[1] - 240) / 260, (first[0] - 320) / 430)
        final = math.atan2((last[1] - 240) / 260, (last[0] - 320) / 430)
        delta = (final - initial + math.pi) % math.tau - math.pi
        theta = (math.tau + delta) * eased
        x, y, sx, sy, rotation = pose
        u, v = (x - 320) / 430, (y - 240) / 260
        angle = initial + theta
        radius = math.hypot(u, v)
        blend = math.sin(math.pi * progress) ** 2
        radius += (1.02 + 0.055 * panel.depth - radius) * blend
        shrink = 1 - (0.12, 0.22, 0.57)[panel.depth] * blend
        return (
            320 + 430 * radius * math.cos(angle),
            240 + 260 * radius * math.sin(angle),
            sx * shrink,
            sy * shrink,
            rotation + 0.13 * math.sin(theta),
        )

    def _table_pose(
        self: Self, panel: Panel, time: float
    ) -> tuple[float, float, float, float, float]:
        """The panel pose without the orbit, used for its start and end anchors."""
        x, y, scale, rotation = self.registration(panel, time)
        table = states(panel)
        dx, dy, sx, sy, tilt = (
            piecewise([(moment, value[axis]) for moment, value in table], time) for axis in range(5)
        )
        hold = piecewise(HOLD, time)
        dx += hold * 4 * math.sin((time - 195532) / 1200 + panel.id)
        dy += hold * 3 * math.sin((time - 195532) / 970 + panel.id)
        tilt += hold * 0.018 * math.sin((time - 195532) / 730 + panel.id)
        return x + dx, y + dy, scale * sx, scale * sy, rotation + tilt

    def edge_alpha(self: Self, panel: Panel, time: float) -> float:
        """The fracture rim's envelope plus the chord accents."""
        value = piecewise(EDGE_BASE, time)
        accent = 0.0
        for anchor in SOLO_CHORDS:
            if anchor - 1 <= time < anchor:
                accent = max(accent, EDGE_ACCENT * (time - anchor + 1))
            elif anchor <= time < anchor + EDGE_ACCENT_MS:
                decay = 1 - (time - anchor) / EDGE_ACCENT_MS
                accent = max(accent, EDGE_ACCENT * decay * decay)
        return min(1.0, value + accent)

    def pulse(
        self: Self, panel: Panel, anchor: int, layer: int, texture: Texture, order: int
    ) -> Image:
        """Expand and fade a copy of the rim edge for one chord."""
        stop = min(RETURN, anchor + PULSE_MS[layer])
        ramp = PULSE_RAMP_MS[layer]
        anchors = (min(stop, anchor + ramp),)

        @cache
        def pose(instant: int) -> tuple[float, float, float, float, float]:
            x, y, sx, sy, rotation = self.pose(panel, instant)
            progress = min(1.0, (instant - anchor) / ramp)
            factor = 1 + PULSE_GROWTH[layer] * (1 - (1 - progress) ** 2)
            return x, y, sx * factor, sy * factor, rotation

        def opacity(instant: int) -> float:
            return float(
                PULSE_ALPHA[layer] * max(0.0, 1 - (instant - anchor) / (stop - anchor)) ** 1.5
            )

        times = sample_times(anchor, stop, 22, anchors)
        return Image(
            f"panel-pulse-{panel.id}-{anchor}-{layer}",
            (at_ms(anchor), at_ms(stop)),
            texture.width,
            texture.height,
            texture.ref,
            transform=Transform(
                position=simplified_curve(
                    anchor,
                    stop,
                    22,
                    anchors,
                    lambda instant: (
                        canvas_x(pose(instant)[0]),
                        canvas_y(pose(instant)[1]),
                    ),
                ),
                scale=simplified_vec2(
                    anchor,
                    stop,
                    22,
                    anchors,
                    lambda instant: (pose(instant)[2], pose(instant)[3]),
                ),
                rotation=angle_curve(times, lambda instant: pose(instant)[4]),
            ),
            opacity=scalar_curve(times, opacity, 0.002),
            order=order,
            fidelity=HERO,
        )

    def elements(self: Self, texture: Callable[[int, str], Texture]) -> list[Image]:
        """Every panel, its black backing, edge and chord ripples in depth order."""
        result = []
        accents = tuple(
            moment
            for anchor in SOLO_CHORDS
            for moment in (anchor - 1, anchor, anchor + EDGE_ACCENT_MS)
            if FRACTURE <= moment <= RETURN
        )
        for panel in self.panels:
            times = sample_times(FRACTURE, RETURN, 33, accents)

            @cache
            def pose(
                instant: int, target: Panel = panel
            ) -> tuple[float, float, float, float, float]:
                return self.pose(target, instant)

            transform = Transform(
                position=simplified_curve(
                    FRACTURE,
                    RETURN,
                    33,
                    (),
                    lambda instant: (
                        canvas_x(pose(instant)[0]),
                        canvas_y(pose(instant)[1]),
                    ),
                ),
                scale=simplified_vec2(
                    FRACTURE,
                    RETURN,
                    33,
                    (),
                    lambda instant: (pose(instant)[2], pose(instant)[3]),
                ),
                rotation=angle_curve(times, lambda instant: pose(instant)[4]),
            )
            order = -70 if panel.depth == 0 else -68 if panel.depth == 1 else -66
            opacity = keyframe_curve(PANEL_OPACITY)
            edge_opacity = scalar_curve(
                times,
                cast(
                    "Callable[[int], float]",
                    lambda instant, target=panel: self.edge_alpha(target, instant),
                ),
            )
            for suffix, element_opacity in (
                ("-black", opacity),
                ("", opacity),
                ("-edge", edge_opacity),
            ):
                art = texture(panel.id, suffix)
                result.append(
                    Image(
                        f"solo-panel-{panel.id:02d}{suffix}",
                        (at_ms(FRACTURE), at_ms(RETURN)),
                        art.width,
                        art.height,
                        art.ref,
                        transform=transform,
                        opacity=element_opacity,
                        order=order,
                        fidelity=HERO,
                    )
                )
            rim = texture(panel.id, "-edge")
            for anchor in SOLO_CHORDS:
                for layer in range(2):
                    result.append(self.pulse(panel, anchor, layer, rim, order))
        return result
