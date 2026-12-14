"""Draw the solo apple, its eight bullet patterns and the devil wings.

The apple's colour layers sway together. The bullet field emits around the
apple, and the wings unfold from and retract into the same centre.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import pairwise
from typing import Any, Self

from scenes import patterns
from scenes.effects import Texture, canvas_x, canvas_y, fraction
from scenes.motion import linear_curve, sample_times, simplified_curve, uniform_curve

from beatwright.author import (
    Curve,
    Ease,
    Fidelity,
    Image,
    Step,
    Transform,
    Tween,
    at_ms,
    curve,
    rad,
    srgb,
    tween,
)

APPLE = Fidelity(0.40, 0.002, locked=True)
PARTICLE = Fidelity(
    2.0,
    0.005,
    motion_budget="per_track",
    anchors=tuple(at_ms(value) for value in (188421, 207976, 209754, 215088, 216199, 216865)),
)
CLIMAX_START = 207976
CLIMAX_END = 209754
APPLE_PRE = 187532


@dataclass(frozen=True, slots=True)
class Solo:
    """The reviewed V7/V7.1 solo tables."""

    seed: str
    palette: tuple[tuple[int, int, int], ...]
    color_names: tuple[str, ...]
    chords_ms: tuple[int, ...]
    apple: Mapping[str, Any]
    bullets: Mapping[str, Any]
    patterns: tuple[Mapping[str, Any], ...]
    wings: Mapping[str, Any]

    @classmethod
    def load(cls: type[Self], document: Mapping[str, Any]) -> Self:
        """Read the solo tables from a captured JSON document."""
        return cls(
            seed=str(document["seed"]),
            palette=tuple(
                (int(color[0]), int(color[1]), int(color[2])) for color in document["palette"]
            ),
            color_names=tuple(str(name) for name in document["color_names"]),
            chords_ms=tuple(int(value) for value in document["chords_ms"]),
            apple=dict(document["apple"]),
            bullets=dict(document["bullets"]),
            patterns=tuple(dict(pattern) for pattern in document["patterns"]),
            wings=dict(document["wings"]),
        )

    def fraction(self: Self, name: str) -> float:
        """Deterministic [0, 1) value from the V7 seed and a name."""
        return float(fraction(f"{self.seed}:{name}"))


def apple_center(time: float, solo: Solo) -> tuple[float, float]:
    """Sway the V7 emission centre slowly around the field centre on both axes."""
    center = solo.apple["v7_center"]
    progress = (time - float(solo.apple["start_ms"])) / 1000
    return (
        320 + float(center["x_amplitude_px"]) * math.sin(progress * float(center["x_rate"])),
        240 + float(center["y_amplitude_px"]) * math.sin(progress * float(center["y_rate"])),
    )


def apple_sway(time: float, solo: Solo) -> tuple[float, float]:
    """Sway the rendered V7.1 apple centre once per cadence period."""
    phase = math.tau * (time - float(solo.apple["start_ms"])) / float(solo.apple["cadence_ms"])
    return (
        320 + float(solo.apple["sway_x_px"]) * math.sin(phase),
        240 + float(solo.apple["sway_y_px"]) * math.sin(phase - 0.72),
    )


def apple_rock(time: float, solo: Solo) -> float:
    """The apple's rotation in radians at one instant."""
    phase = math.tau * (time - float(solo.apple["start_ms"])) / float(solo.apple["cadence_ms"])
    return math.radians(float(solo.apple["rock_degrees"])) * math.sin(phase)


def tremor(time: float, index: int, solo: Solo) -> tuple[float, float]:
    """The outline layers' seeded high-frequency jitter."""
    return (
        float(solo.apple["tremor_x_px"]) * math.sin(time * 0.19 + index * 1.83),
        float(solo.apple["tremor_y_px"]) * math.sin(time * 0.23 + index * 0.91),
    )


def _oscillation_times(start: int, end: int, half_period: float) -> list[int]:
    times = [start]
    index = 1
    while start + round(index * half_period) < end:
        times.append(start + round(index * half_period))
        index += 1
    times.append(end)
    return sorted(set(times))


def oscillation_curve(start: int, end: int, low: float, high: float, cadence: float) -> Curve:
    """A cosine oscillation sampled at half periods, eased in and out."""
    times = _oscillation_times(start, end, cadence / 2)

    def value(time: int) -> float:
        return low + (high - low) * (0.5 - 0.5 * math.cos(math.tau * (time - start) / cadence))

    points = [(time, value(time)) for time in times]
    return curve(
        points[0][1],
        tuple(
            tween(at_ms(first), at_ms(last), first_value, last_value, Ease.IN_OUT_SINE)
            for (first, first_value), (last, last_value) in pairwise(points)
        ),
    )


def rock_curve(solo: Solo, start: int, end: int) -> Curve:
    """The apple's quarter-cadence rock, eased between sampled angles."""
    times = _oscillation_times(start, end, float(solo.apple["cadence_ms"]) / 4)
    points = [(time, rad(apple_rock(time, solo))) for time in times]
    return curve(
        points[0][1],
        tuple(
            tween(at_ms(first), at_ms(last), first_value, last_value, Ease.IN_OUT_SINE)
            for (first, first_value), (last, last_value) in pairwise(points)
        ),
    )


def whitened(color: tuple[int, int, int], whiten: float) -> tuple[int, int, int]:
    """Lift one palette colour toward white by a fixed ratio."""
    red, green, blue = color
    return (
        round(red + (255 - red) * whiten),
        round(green + (255 - green) * whiten),
        round(blue + (255 - blue) * whiten),
    )


def hex_color(color: tuple[int, int, int]) -> str:
    """Encode an RGB triple as an sRGB authoring hex."""
    return f"#{color[0]:02x}{color[1]:02x}{color[2]:02x}"


def palette_events(
    solo: Solo, start: int, end: int, group: str = "apple"
) -> list[tuple[int, tuple[int, int, int]]]:
    """The sprite's held colours for chord hits and climax eighth flashes."""
    events = [
        (time, solo.palette[index % len(solo.palette)])
        for index, time in enumerate(solo.chords_ms)
        if start <= time < end
    ]
    for index in range(8):
        time = round(CLIMAX_START + index * float(solo.wings["eighth_ms"]))
        if start <= time < min(end, CLIMAX_END):
            choice = (int(solo.fraction(f"{group}:flash") * 8) + index * 3) % len(solo.palette)
            events = [(existing, color) for existing, color in events if existing != time]
            events.append((time, solo.palette[choice]))
    events.sort()
    if not events or events[0][0] > start:
        events.insert(0, (start, solo.palette[0]))
    return events


def color_curve(
    solo: Solo, start: int, end: int, group: str = "apple", whiten: float = 0.0
) -> Curve:
    """A sprite colour track with instant hits, eased holds and climax flashes."""
    events = [
        (time, whitened(color, whiten)) for time, color in palette_events(solo, start, end, group)
    ]
    segments = []
    for index in range(1, len(events)):
        time, color = events[index]
        duration = (
            int(solo.apple["climax_color_ms"])
            if CLIMAX_START <= time < CLIMAX_END
            else int(solo.apple["standard_color_ms"])
        )
        stop = min(end, time + duration)
        if stop <= time:
            continue
        segments.append(
            tween(
                at_ms(time),
                at_ms(stop),
                srgb(hex_color(events[index - 1][1])),
                srgb(hex_color(color)),
                Ease.IN_OUT_SINE,
            )
        )
    return curve(srgb(hex_color(events[0][1])), tuple(segments))


@dataclass(frozen=True, slots=True)
class AppleStack:
    """Draw the solo apple's aura, three outlines, fill and palette flashes."""

    solo: Solo
    aura: Texture
    outline: Texture
    fill: Texture

    def elements(self: Self) -> list[Image]:
        """Every apple layer and flash in draw order."""
        apple = self.solo.apple
        start = int(apple["start_ms"])
        fade_start = int(apple["fade_start_ms"])
        fade_end = int(apple["fade_end_ms"])
        base = float(apple["base_scale"])
        specs = (
            (
                "aura",
                self.aura,
                float(apple["aura_scale"]),
                float(apple["aura_opacity_high"]),
                0,
                0.0,
            ),
            (
                "outline-outer",
                self.outline,
                float(apple["outline_scale"]["outer"]),
                float(apple["outline_opacity"]["outer"]),
                1,
                float(apple["outline_whiten"]["outer"]),
            ),
            (
                "outline-middle",
                self.outline,
                float(apple["outline_scale"]["middle"]),
                float(apple["outline_opacity"]["middle"]),
                2,
                float(apple["outline_whiten"]["middle"]),
            ),
            (
                "outline-inner",
                self.outline,
                float(apple["outline_scale"]["inner"]),
                float(apple["outline_opacity"]["inner"]),
                3,
                float(apple["outline_whiten"]["inner"]),
            ),
            ("fill", self.fill, 1.0, float(apple["opacity"]), 0, 0.0),
        )
        result: list[Image] = []
        for order, (name, texture, mult, alpha, tremor_index, whiten) in enumerate(specs):

            def point(time: int, j: int = tremor_index) -> tuple[float, float]:
                x, y = apple_sway(time, self.solo)
                if j:
                    dx, dy = tremor(time, j, self.solo)
                    x, y = x + dx, y + dy
                return canvas_x(x), canvas_y(y)

            times = sample_times(
                start, fade_end, 44 if tremor_index else 55, (*self.solo.chords_ms, fade_start)
            )
            result.append(
                Image(
                    f"v7-solo-apple-{name}",
                    (at_ms(APPLE_PRE), at_ms(fade_end)),
                    texture.width,
                    texture.height,
                    texture.ref,
                    transform=Transform(
                        position=linear_curve(times, point),
                        rotation=rock_curve(self.solo, start, fade_end),
                        scale=uniform_curve(
                            oscillation_curve(
                                start,
                                fade_end,
                                base * mult,
                                base * mult * float(apple["scale_growth"]),
                                float(apple["cadence_ms"]),
                            )
                        ),
                    ),
                    opacity=self._opacity(
                        name == "aura", alpha, APPLE_PRE, start, fade_start, fade_end
                    ),
                    tint=color_curve(self.solo, start, fade_end, "apple", whiten),
                    order=3020 + order,
                    fidelity=APPLE,
                )
            )
        result.extend(self._flashes(start, fade_end, base))
        return result

    def _opacity(
        self: Self,
        aura: bool,
        alpha: float,
        pre: int,
        start: int,
        fade_start: int,
        fade_end: int,
    ) -> Curve:
        segments: list[Tween | Step] = [tween(at_ms(pre), at_ms(start), 0.0, alpha, Ease.IN_QUINT)]
        if aura:
            low = float(self.solo.apple["aura_opacity_low"])
            high = float(self.solo.apple["aura_opacity_high"])
            segments.append(tween(at_ms(start), at_ms(start + 120), alpha, low, Ease.IN_OUT_SINE))
            oscillation = oscillation_curve(
                start + 120, fade_start, low, high, float(self.solo.apple["cadence_ms"])
            )
            segments.extend(oscillation.segments)
            level = low + (high - low) * (
                0.5
                - 0.5
                * math.cos(
                    math.tau * (fade_start - (start + 120)) / float(self.solo.apple["cadence_ms"])
                )
            )
        else:
            level = alpha
        segments.append(tween(at_ms(fade_start), at_ms(fade_end), level, 0.0, Ease.IN_QUINT))
        return curve(0.0, tuple(segments))

    def _flashes(self: Self, start: int, fade_end: int, base: float) -> list[Image]:
        apple = self.solo.apple
        result = []
        events = palette_events(self.solo, start, fade_end, "apple")[1:]
        for index, (time, color) in enumerate(events, 1):
            for label, duration_key, growth, alpha in (
                ("near", "flash_near_ms", 1.38, 0.42),
                ("far", "flash_far_ms", 1.62, 0.25),
            ):
                end = min(fade_end, time + int(apple[duration_key]))
                ramp = min(end, time + 22)
                segments = [tween(at_ms(time), at_ms(ramp), 0.0, alpha, Ease.OUT_QUAD)]
                if ramp < end:
                    segments.append(tween(at_ms(ramp), at_ms(end), alpha, 0.0, Ease.OUT_QUAD))
                result.append(
                    Image(
                        f"v71-solo-apple-flash-{index}-{label}",
                        (at_ms(time), at_ms(end)),
                        self.outline.width,
                        self.outline.height,
                        self.outline.ref,
                        transform=Transform(
                            position=linear_curve(
                                sample_times(time, end, 55),
                                lambda instant: (
                                    canvas_x(apple_sway(instant, self.solo)[0]),
                                    canvas_y(apple_sway(instant, self.solo)[1]),
                                ),
                            ),
                            rotation=curve(
                                rad(apple_rock(time, self.solo)),
                                (
                                    tween(
                                        at_ms(time),
                                        at_ms(end),
                                        rad(apple_rock(time, self.solo)),
                                        rad(apple_rock(end, self.solo)),
                                    ),
                                ),
                            ),
                            scale=curve(
                                (base * 1.08, base * 1.08),
                                (
                                    tween(
                                        at_ms(time),
                                        at_ms(end),
                                        (base * 1.08, base * 1.08),
                                        (base * growth, base * growth),
                                        Ease.OUT_QUAD,
                                    ),
                                ),
                            ),
                        ),
                        opacity=curve(0.0, tuple(segments)),
                        tint=srgb(hex_color(color)),
                        order=3030,
                        fidelity=APPLE,
                    )
                )
        return result


def bullet_geometry(solo: Solo, apple_extent: float) -> tuple[int, int, float]:
    """Bullet lifetime, emission gap and spawn radius for the reviewed field."""
    config = solo.bullets
    speed = float(config["speed_px_ms"])
    diameter = float(config["diameter_px"])
    growth = float(config["growth"])
    size_range = (float(config["size_range"][0]), float(config["size_range"][1]))
    duration = math.ceil(float(config["travel_px"]) / speed)
    max_size = diameter * max(size_range) * growth
    gap = math.ceil((float(config["gap_px"]) + max_size + diameter * 0.4) / speed)
    spawn = (
        apple_extent
        + float(config["apple_gap_px"])
        + diameter * max(size_range) / 2
        - float(config["inward_px"])
    )
    return duration, gap, spawn


@dataclass(frozen=True, slots=True)
class BulletField:
    """The eight V7 danmaku sections emitted around the apple."""

    solo: Solo
    apple_extent: float
    textures: Mapping[int, Texture]

    def elements(self: Self) -> list[Image]:
        """Emit bullets in depth-band order."""
        config = self.solo.bullets
        groups = int(config["groups"])
        per_group = int(config["per_group"])
        speed = float(config["speed_px_ms"])
        diameter = float(config["diameter_px"])
        growth = float(config["growth"])
        size_range = (float(config["size_range"][0]), float(config["size_range"][1]))
        fade_in = int(config["fade_in_ms"])
        duration, gap, spawn = bullet_geometry(self.solo, self.apple_extent)
        buckets: list[list[tuple[str, int, Image]]] = [[] for _ in range(4)]
        for section, spec in enumerate(self.solo.patterns):
            start, stop = self.solo.chords_ms[section : section + 2]
            last = stop - gap
            for group in range(groups):
                group_id = f"v7-bullet-{section}-{group}"
                factor = size_range[0] + self.solo.fraction(f"{group_id}:size") * (
                    size_range[1] - size_range[0]
                )
                size = diameter * factor
                band = (group + section) % 4
                colors = spec.get("group_colors", [section])
                color = int(colors[group % len(colors)])
                texture = self.textures[color]
                for index in range(per_group):
                    emission = index / (per_group - 1)
                    birth = round(start + (last - start) * emission)
                    end = birth + duration
                    origin = apple_center(birth, self.solo)

                    def point(
                        time: int,
                        birth: int = birth,
                        origin: tuple[float, float] = origin,
                        emission: float = emission,
                        group: int = group,
                        spec: Mapping[str, Any] = spec,
                    ) -> tuple[float, float]:
                        progress = (time - birth) / duration
                        angle = patterns.angle(spec, group, groups, emission, progress)
                        radius = spawn + (time - birth) * speed
                        return (
                            canvas_x(origin[0] + radius * math.cos(angle)),
                            canvas_y(origin[1] + radius * math.sin(angle)),
                        )

                    scale = size / texture.visible_width
                    image = Image(
                        f"{group_id}-{index}",
                        (at_ms(birth), at_ms(end)),
                        texture.width,
                        texture.height,
                        texture.ref,
                        transform=Transform(
                            position=simplified_curve(birth, end, 33, (), point),
                            scale=curve(
                                (scale, scale),
                                (
                                    tween(
                                        at_ms(birth),
                                        at_ms(end),
                                        (scale, scale),
                                        (scale * growth, scale * growth),
                                    ),
                                ),
                            ),
                        ),
                        opacity=curve(
                            0.0,
                            (
                                tween(
                                    at_ms(birth),
                                    at_ms(birth + fade_in),
                                    0.0,
                                    0.9,
                                    Ease.OUT_QUAD,
                                ),
                                tween(at_ms(end - 120), at_ms(end), 0.9, 0.0),
                            ),
                        ),
                        order=-60 + band,
                        fidelity=PARTICLE,
                    )
                    buckets[band].append((group_id, birth, image))
        result: list[Image] = []
        for bucket in buckets:
            result.extend(
                image for _, _, image in sorted(bucket, key=lambda item: (item[0], -item[1]))
            )
        return result


def bezier(
    start: tuple[float, float],
    control_a: tuple[float, float],
    control_b: tuple[float, float],
    end: tuple[float, float],
    progress: float,
) -> list[float]:
    """One point on a cubic Bezier segment."""
    return [
        (1 - progress) ** 3 * start[index]
        + 3 * (1 - progress) ** 2 * progress * control_a[index]
        + 3 * (1 - progress) * progress**2 * control_b[index]
        + progress**3 * end[index]
        for index in range(2)
    ]


def resample(points: list[list[float]], count: int) -> list[tuple[float, float]]:
    """Evenly space a polyline into ``count`` points."""
    distances = [0.0]
    for first, last in pairwise(points):
        distances.append(distances[-1] + math.dist(first, last))
    result = []
    index = 0
    for position in range(count):
        target = distances[-1] * position / (count - 1)
        while index < len(points) - 2 and distances[index + 1] < target:
            index += 1
        fraction_along = (target - distances[index]) / (distances[index + 1] - distances[index])
        result.append(
            (
                points[index][0] + (points[index + 1][0] - points[index][0]) * fraction_along,
                points[index][1] + (points[index + 1][1] - points[index][1]) * fraction_along,
            )
        )
    return result


def wing_curves(contour_points: int, rib_points: int) -> dict[str, list[tuple[float, float]]]:
    """The devil-wing contour and its three ribs, in apple-local coordinates."""
    root = (24.0, 4.0)
    shoulder = (112.0, -100.0)
    tip = (365.0, -150.0)
    lower = (308.0, 78.0)
    middle = (199.0, 102.0)
    inner = (111.0, 82.0)
    segments = (
        (root, (46.0, -72.0), (77.0, -110.0), shoulder),
        (shoulder, (175.0, -129.0), (293.0, -165.0), tip),
        (tip, (312.0, -97.0), (279.0, -24.0), lower),
        (lower, (261.0, 28.0), (238.0, 40.0), middle),
        (middle, (163.0, 51.0), (140.0, 49.0), inner),
        (inner, (80.0, 30.0), (50.0, 17.0), root),
    )
    outline = [bezier(*segment, index / 80) for segment in segments for index in range(80)]
    outline.append(list(root))
    curves = {"contour": resample(outline, contour_points)}
    for index, end in enumerate((lower, middle, inner)):
        rib = [
            bezier(
                shoulder,
                (shoulder[0] + 35, shoulder[1] + 65),
                (end[0] - 20, end[1] - 40),
                end,
                position / 100,
            )
            for position in range(101)
        ]
        curves[f"rib-{index}"] = resample(rib, rib_points)
    return curves


def smoothstep(value: float) -> float:
    """Clamp the input and apply cubic smoothstep."""
    value = max(0.0, min(1.0, value))
    return value * value * (3 - 2 * value)


def unfold(time: float, solo: Solo) -> float:
    """How far the six downbeats have opened the wing, from 0 to 1."""
    start = float(solo.wings["start_ms"])
    end = float(solo.wings["climax_ms"])
    if time <= start:
        return 0.0
    if time >= end:
        return 1.0
    beats = [round(start + index * float(solo.wings["downbeat_ms"])) for index in range(1, 7)]
    return sum(smoothstep((time - (beat - 180)) / 180) for beat in beats) / 6


def wing_point(
    side: int, point: tuple[float, float], time: float, solo: Solo
) -> tuple[float, float]:
    """One wing dot's position before suction begins."""
    opened = unfold(time, solo)
    spread = 0.20 + 0.80 * opened
    flap = math.sin((time - float(solo.wings["start_ms"])) / float(solo.wings["flap_divisor_ms"]))
    x, y = point
    location = apple_center(time, solo)
    return (
        location[0] + side * x * spread * (1 + float(solo.wings["horizontal_flap_ratio"]) * flap),
        location[1]
        + y
        - x * 0.26 * (1 - opened)
        + x * float(solo.wings["vertical_flap_ratio"]) * flap,
    )


@dataclass(frozen=True, slots=True)
class DevilWings:
    """The 504 rim dots that unfold into devil wings, then suction into the apple."""

    solo: Solo
    rim: Texture

    def elements(self: Self) -> list[Image]:
        """Every wing dot in side, curve and index order."""
        config = self.solo.wings
        curves = wing_curves(int(config["contour_points"]), int(config["rib_points"]))
        scale = float(config["diameter_px"]) / self.rim.visible_width
        start = int(config["start_ms"])
        suction_start = int(config["suction_start_ms"])
        stagger = int(config["suction_stagger_ms"])
        travel = int(config["suction_travel_ms"])
        fade_in = int(config["fade_in_ms"])
        fade_out = int(config["suction_fade_ms"])
        opacity = float(config["opacity"])
        distances = [math.hypot(*point) for points in curves.values() for point in points]
        low, high = min(distances), max(distances)
        anchors = [int(config["climax_ms"]), int(config["flash_end_ms"]), *self.solo.chords_ms]
        result = []
        for side in (-1, 1):
            for name, curve_points in curves.items():
                for index, point in enumerate(curve_points):
                    distance = math.hypot(*point)
                    rank = (distance - low) / (high - low) if high > low else 0.0
                    begin = suction_start + round(rank * stagger)
                    arrival = begin + travel

                    def position(
                        time: int,
                        side: int = side,
                        point: tuple[float, float] = point,
                        begin: int = begin,
                        arrival: int = arrival,
                    ) -> tuple[float, float]:
                        if time <= begin:
                            x, y = wing_point(side, point, time, self.solo)
                            return canvas_x(x), canvas_y(y)
                        progress = min(1.0, (time - begin) / (arrival - begin)) ** 2
                        origin = wing_point(side, point, begin, self.solo)
                        target = apple_sway(time, self.solo)
                        return (
                            canvas_x(origin[0] + (target[0] - origin[0]) * progress),
                            canvas_y(origin[1] + (target[1] - origin[1]) * progress),
                        )

                    result.append(
                        Image(
                            f"v7-wing-{side}-{name}-{index}",
                            (at_ms(start), at_ms(arrival)),
                            self.rim.width,
                            self.rim.height,
                            self.rim.ref,
                            transform=Transform(
                                position=simplified_curve(
                                    start, arrival, 20, (*anchors, begin, arrival), position
                                ),
                                scale=(scale, scale),
                            ),
                            opacity=curve(
                                0.0,
                                (
                                    tween(
                                        at_ms(start),
                                        at_ms(start + fade_in),
                                        0.0,
                                        opacity,
                                        Ease.OUT_QUAD,
                                    ),
                                    tween(
                                        at_ms(arrival - fade_out),
                                        at_ms(arrival),
                                        opacity,
                                        0.0,
                                        Ease.IN_OUT_SINE,
                                    ),
                                ),
                            ),
                            tint=color_curve(self.solo, start, arrival, f"wing-{side}-{name}"),
                            order=3000,
                            fidelity=PARTICLE,
                        )
                    )
        return result


PENTAGRAM_PRE = 187532
PENTAGRAM_START = 188421
PENTAGRAM_END = 216614
PENTAGRAM_FADE = 216170
PENTAGRAM_CADENCE = 1777.7777777777778
PENTAGRAM_GROWTH = 1.2
PENTAGRAM_LAYERS = (
    ("outer", 2.21, 1.0, 7111.111111111111),
    ("inner", 1.4, -1.0, 10666.666666666666),
)


@dataclass(frozen=True, slots=True)
class PentagramStack:
    """The reviewed V7.1/V7.2 pentagram pair inside the solo apple."""

    solo: Solo
    texture: Texture

    def elements(self: Self) -> list[Image]:
        """Draw both rings with a swaying centre, linear spin, stepped scale and palette."""
        base = float(self.solo.apple["base_scale"])
        half = PENTAGRAM_CADENCE / 2
        times = sorted(
            {
                PENTAGRAM_PRE,
                PENTAGRAM_END,
                *(
                    round(PENTAGRAM_START + index * half)
                    for index in range(-2, 40)
                    if PENTAGRAM_PRE < round(PENTAGRAM_START + index * half) < PENTAGRAM_END
                ),
            }
        )
        position_times = sample_times(
            PENTAGRAM_START,
            PENTAGRAM_END,
            55,
            (*self.solo.chords_ms, PENTAGRAM_FADE),
        )
        position = linear_curve(
            position_times,
            lambda time: (
                canvas_x(apple_sway(time, self.solo)[0]),
                canvas_y(apple_sway(time, self.solo)[1]),
            ),
        )
        tint = color_curve(self.solo, PENTAGRAM_START, PENTAGRAM_END)
        result: list[Image] = []
        for name, multiplier, direction, period in PENTAGRAM_LAYERS:
            scale_base = base * multiplier

            def value(time: int, base_value: float = scale_base) -> float:
                phase = math.tau * (time - PENTAGRAM_START) / PENTAGRAM_CADENCE
                return base_value + base_value * (PENTAGRAM_GROWTH - 1) * (
                    0.5 - 0.5 * math.cos(phase)
                )

            scale = curve(
                (value(times[0]), value(times[0])),
                tuple(
                    tween(
                        at_ms(first),
                        at_ms(last),
                        (value(first), value(first)),
                        (value(last), value(last)),
                    )
                    for first, last in pairwise(times)
                ),
            )

            def angle(
                time: int,
                spin: float = direction,
                period_value: float = period,
            ) -> float:
                return spin * math.tau * (time - PENTAGRAM_START) / period_value

            result.append(
                Image(
                    f"pentagram-{name}",
                    (at_ms(PENTAGRAM_PRE), at_ms(PENTAGRAM_END)),
                    self.texture.width,
                    self.texture.height,
                    self.texture.ref,
                    transform=Transform(
                        position=position,
                        rotation=curve(
                            rad(angle(PENTAGRAM_PRE)),
                            (
                                tween(
                                    at_ms(PENTAGRAM_PRE),
                                    at_ms(PENTAGRAM_END),
                                    rad(angle(PENTAGRAM_PRE)),
                                    rad(angle(PENTAGRAM_END)),
                                ),
                            ),
                        ),
                        scale=scale,
                    ),
                    opacity=curve(
                        0.0,
                        (
                            tween(
                                at_ms(PENTAGRAM_PRE),
                                at_ms(PENTAGRAM_START),
                                0.0,
                                0.5,
                                Ease.IN_QUINT,
                            ),
                            tween(
                                at_ms(PENTAGRAM_START),
                                at_ms(PENTAGRAM_FADE),
                                0.5,
                                0.5,
                            ),
                            tween(
                                at_ms(PENTAGRAM_FADE),
                                at_ms(PENTAGRAM_END),
                                0.5,
                                0.0,
                                Ease.IN_QUINT,
                            ),
                        ),
                    ),
                    tint=tint,
                    order=3010,
                    fidelity=APPLE,
                )
            )
        return result
