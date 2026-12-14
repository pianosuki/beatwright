"""The scene sources `beatwright init` writes for its templates."""

from __future__ import annotations

import io
import json
from pathlib import Path

from PIL import Image

from beatwright.model import JsonObject

SCENE = '''"""Move a blue rectangle across the center of the canvas.

Change `fill` to try a different color. The rectangle exports directly to osu!.
For moving or rotating artwork, define `build_timeline(ctx)` in scenes/timeline.py
and register it with `beatwright project timeline PROJECT scenes.timeline --revision N`.
Run `beatwright timeline compile PROJECT --revision N` with the updated revision.
"""

from beatwright.author import BuildContext, Rect, Scene, Transform, at_ms, tween


def build(ctx: BuildContext) -> Scene:
    """Move the rectangle 200 logical pixels in two seconds."""
    start, end = at_ms(0), at_ms(2000)
    x, y = ctx.canvas.center
    accent = Rect(
        id="accent",
        during=(start, end),
        width=160,
        height=90,
        fill="#4488ff",
        transform=Transform(position=tween(start, end, (x - 100, y), (x + 100, y))),
    )
    return Scene("main", ctx.canvas, (accent,))
'''

BEAT_TIMING = '''"""Show one bar per beat using the project tempo map."""

from beatwright.author import BuildContext, Rect, Scene, Transform, at_ms

START_MS = 0  # Set to the song time of the first beat to show.


def build(ctx: BuildContext) -> Scene:
    """Draw eight bars, each visible for one beat."""
    x, y = ctx.canvas.center
    first = at_ms(START_MS)
    items = []
    for index in range(8):
        start = ctx.offset_beats(first, index)
        end = ctx.offset_beats(first, index + 1)
        items.append(
            Rect(
                id=f"bar-{index}",
                during=(start, end),
                width=60,
                height=220,
                fill="#4488ff",
                transform=Transform(position=(x - 350 + index * 100, y)),
            )
        )
    return Scene("main", ctx.canvas, tuple(items))
'''

MAP_RHYTHM = '''"""Pulse once per distinct attack time. Inspect cues with `beatwright rhythm`."""

from fractions import Fraction
from itertools import pairwise

from beatwright.author import BuildContext, Rect, Scene, Transform, at_ms, curve, tween
from beatwright.author.rhythm import Phrase

PULSE_MS = 120
COLOR = "#4488ff"
FINISH_LAST_PULSE = False  # Set True to finish the last fade past the cutoff.


def build(ctx: BuildContext) -> Scene:
    """Draw the saved attacks at their original song times."""
    if type(PULSE_MS) is not int or PULSE_MS <= 0:
        raise ValueError("PULSE_MS must be a positive integer")
    phrase = Phrase.from_data(ctx.data("data/phrase.json"))
    times = phrase.pulse_times()
    end = Fraction(phrase.end_ms)
    if type(FINISH_LAST_PULSE) is not bool:
        raise ValueError("FINISH_LAST_PULSE must be True or False")
    if times and FINISH_LAST_PULSE:
        end = max(end, times[-1] + PULSE_MS)
    fades = tuple(
        tween(at_ms(time), at_ms(min(time + PULSE_MS, next_time)), 1, 0)
        for time, next_time in pairwise((*times, end))
    )
    pulse = Rect(
        id="pulse",
        during=(at_ms(phrase.start_ms), at_ms(end)),
        width=ctx.canvas.width / 6,
        height=ctx.canvas.height / 6,
        fill=COLOR,
        transform=Transform(position=ctx.canvas.center),
        opacity=curve(0, fades),
    )
    return Scene("main", ctx.canvas, (pulse,))
'''

ORBIT = '''"""An unfolding lantern. All times are absolute song milliseconds."""

from bisect import bisect_left, bisect_right
from dataclasses import replace
from math import cos, exp, pi, sin, tau

from beatwright.author import BuildContext, Fidelity, Scene, Timeline, at_ms, srgb
from beatwright.author.rhythm import Phrase
from beatwright.author.spatial import sample_wireframe

PETALS = 8
CROWNS = (srgb("#62cbdc"), srgb("#ffdb96"))
SWEEP = 1.6  # Camera travel in radians.
FIT_PX = 0.45  # Set to zero to keep every sample before export.


def build(ctx: BuildContext) -> Scene:
    """The compiled timeline below draws the entire shot."""
    return Scene("orbit", ctx.canvas, ())


def build_timeline(ctx: BuildContext) -> Timeline:
    score = Phrase.from_data(ctx.data("data/phrase.json"))
    start, end = score.start_ms, score.end_ms
    heads = score.attacks
    times = [hit.time_ms for hit in heads]
    pins = set(times)
    keys = score.columns
    petals = PETALS
    if keys:
        if keys > 18 or any(h.column is None for h in score.carry_in + heads):
            raise ValueError("Orbit expects a column on every note and up to 18 keys")
        # Repeat the pattern around the axis on small keyboards.
        petals = keys * max(1, round(PETALS / keys))
        pins.update(hit.end_ms for hit in score.releases)
        holds = score.carry_in + heads
        starts = [sorted(h.time_ms for h in holds if h.column == k and h.end_ms is not None)
                  for k in range(keys)]
        ends = [sorted(h.end_ms for h in holds if h.column == k and h.end_ms is not None)
                for k in range(keys)]
    anchors = tuple(at_ms(str(ms)) for ms in sorted(pins))

    def project(time):
        ms = float(time)
        u = (ms - start) / (end - start)
        yaw = SWEEP * (u - 0.5)
        tilt = 0.4 + 0.55 * sin(pi * u)

        def point(angle, radius, height):
            a = angle + yaw
            x, z = radius * cos(a), radius * sin(a)
            y = height * cos(tilt) - z * sin(tilt)
            depth = 5 + height * sin(tilt) + z * cos(tilt)
            scale = 1.15 * ctx.canvas.height / depth
            return x * scale, y * scale, depth, scale

        spread = lift = 0.0
        bloom = [0.0] * petals
        previous = None
        for hit in heads[bisect_left(times, ms - 600):bisect_right(times, ms + 60)]:
            age = ms - hit.time_ms
            strength = exp(-abs(age) / (24 if age < 0 else 135))
            if keys:
                # One pulse per chord. Each finger opens a separate wing.
                if hit.time_ms != previous:
                    spread += strength
                previous = hit.time_ms
                bloom[hit.column] = max(bloom[hit.column], strength)
            elif hit.kind == "circle":
                spread += strength
            else:
                lift += strength

        if keys:
            for k in range(keys):
                released = bisect_right(ends[k], ms)
                if bisect_right(starts[k], ms) > released:
                    bloom[k] = max(bloom[k], 0.77)
                elif released:
                    tail = exp(-(ms - ends[k][released - 1]) / 170)
                    bloom[k] = max(bloom[k], 0.77 * tail)

        radius = 1.48 + 0.24 * min(spread, 1.6)
        height = 0.42 + 0.32 * min(lift, 1.6)
        for i in range(petals):
            a = tau * i / petals
            b = a + pi / petals
            tip = point(a, radius, 0)
            next_tip = point(2 * b - a, radius, 0)
            opening = bloom[i % keys] if keys else 0
            for side, sign in enumerate((-1, 1)):
                crown = point(b + sign * 0.24 * opening, 0.73 + 0.66 * opening,
                              sign * (height + 0.64 * opening))
                pole = point(0, 0, sign * 1.28)
                yield i, 3 * side, tip, crown
                yield i, 3 * side + 1, crown, next_tip
                yield i, 3 * side + 2, crown, pole

    capture = sample_wireframe(
        canvas=ctx.canvas,
        during=(at_ms(start), at_ms(end)),
        project=project,
        width=0.014,
        step_ms=40,
        fidelity=Fidelity(pixel_tolerance=0.4, anchors=anchors),
    )
    strokes = capture.strokes("lantern", pixel=ctx.asset("pixel"), fit="corridor", fit_px=FIT_PX)
    lines = tuple(replace(s.image, tint=CROWNS[s.edge // 3]) for s in strokes)
    return Timeline(ctx.canvas, lines)
'''

TAIKO_ORBIT = '''"""A resonating drum. All times are absolute song milliseconds."""

from bisect import bisect_left, bisect_right
from dataclasses import replace
from math import cos, exp, pi, sin, tau

from beatwright.author import BuildContext, Fidelity, Scene, Timeline, at_ms, srgb
from beatwright.author.rhythm import Phrase
from beatwright.author.spatial import sample_wireframe

RIBS = 16
RIM = srgb("#75d6e7")
SKIN = srgb("#ffdb96")
WAVE = 0.31  # Radius added by a passing roll tick.
FIT_PX = 0.45


def build(ctx: BuildContext) -> Scene:
    """The compiled timeline draws the drum."""
    return Scene("orbit", ctx.canvas, ())


def build_timeline(ctx: BuildContext) -> Timeline:
    score = Phrase.from_data(ctx.data("data/phrase.json"))
    start, end = score.start_ms, score.end_ms
    heads, ticks = score.attacks, score.subdivisions
    times = [n.time_ms for n in heads]
    beats = [t.time_ms for t in ticks]
    swells = [n for n in score.sustains if n.kind == "swell"]
    # A roll ends without a separate impulse. At a shared delivery millisecond,
    # sample the ripple at the attack or cut. Keep its exact time in the score.
    pins = set(times)
    occupied = {start, end, *(round(ms) for ms in times)}
    for ms in beats:
        if round(ms) not in occupied:
            pins.add(ms)
            occupied.add(round(ms))
    anchors = tuple(at_ms(str(ms)) for ms in sorted(pins))

    def project(time):
        ms = float(time)
        u = (ms - start) / (end - start)
        yaw = 0.88 * sin(tau * u - 0.7)
        tilt = 0.48 * cos(pi * u)
        spin = 1.35 * u
        centre = rim = twist = 0.0

        # One impulse per object. A finish adds weight without a second hit.
        for hit in heads[bisect_left(times, ms - 700) : bisect_right(times, ms + 55)]:
            age = ms - hit.time_ms
            pulse = exp(-abs(age) / (22 if age < 0 else 150))
            if hit.drum.strong:
                pulse *= 1.65
            if hit.drum.side == "rim" or hit.kind == "roll":
                rim = max(rim, pulse)
            else:
                centre = max(centre, pulse)

        # The quota controls the opening angle. A swell has no timed ticks.
        for swell in swells:
            if swell.time_ms <= ms < swell.end_ms:
                phase = (ms - swell.time_ms) / (swell.end_ms - swell.time_ms)
                twist = max(twist, sin(pi * phase) ** 2 * min(1.6, swell.drum.required_hits / 10))

        # Use the index within the original roll so a cut keeps the wave in phase.
        ripples = []
        for tick in ticks[bisect_left(beats, ms - 420) : bisect_right(beats, ms + 40)]:
            age = ms - tick.time_ms
            front = tau * (3 * tick.index / RIBS + max(age, 0) / 950)
            ripples.append((front, exp(-abs(age) / (18 if age < 0 else 120))))

        def point(angle, r, z):
            a = angle + spin
            x, y = r * cos(a), r * sin(a)
            x, z = x * cos(yaw) + z * sin(yaw), z * cos(yaw) - x * sin(yaw)
            y, z = y * cos(tilt) - z * sin(tilt), z * cos(tilt) + y * sin(tilt)
            depth = 6.8 + z
            scale = 1.36 * ctx.canvas.height / depth
            return x * scale, y * scale, depth, scale

        face, back, iris = [], [], []
        for i in range(RIBS):
            a = tau * i / RIBS
            wave = max((power * max(0, cos(a - front)) ** 8 for front, power in ripples), default=0)
            r = 1.68 + 0.22 * rim + WAVE * wave
            fold = 0.21 * sin(3 * a + 2 * spin) + 0.26 * wave
            face.append(point(a, r, fold - 0.20 - 0.19 * rim))
            back.append(point(a + pi / RIBS, r - 0.13, 0.4 - fold + 0.35 * twist))
            iris.append(
                point(
                    a + 0.42 + twist,
                    0.33 + 0.34 * centre + 0.32 * twist,
                    -0.30 - 0.65 * centre + 0.32 * sin(2 * a + twist),
                )
            )

        for i in range(RIBS):
            j = (i + 1) % RIBS
            yield i, 0, face[i], face[j]
            yield i, 1, back[i], back[j]
            yield i, 2, face[i], back[i]
            yield i, 3, face[i], iris[i]
            yield i, 4, iris[i], iris[j]

    capture = sample_wireframe(
        canvas=ctx.canvas,
        during=(at_ms(start), at_ms(end)),
        project=project,
        width=0.014,
        step_ms=32,
        prefer_anchors=True,
        fidelity=Fidelity(pixel_tolerance=0.4, anchors=anchors, time_tolerance_ms=0.5),
    )
    strokes = capture.strokes("drum", pixel=ctx.asset("pixel"), fit="corridor", fit_px=FIT_PX)
    lines = tuple(replace(s.image, tint=RIM if s.edge < 3 else SKIN) for s in strokes)
    return Timeline(ctx.canvas, lines)
'''

CATCH_ORBIT = '''"""Skylark. Fold two wings along a moving ridge, then fan out the tail."""

from bisect import bisect_left, bisect_right
from dataclasses import replace
from math import cos, exp, pi, sin, tau

from beatwright.author import BuildContext, Fidelity, Scene, Timeline, at_ms, srgb
from beatwright.author.rhythm import Phrase
from beatwright.author.spatial import sample_wireframe

FEATHERS = 9
LIFT = 0.52
DETAIL = True  # Set False to animate only the mapped onsets.
FIT_PX = 0.45
ICE, SEA, SUN = (srgb(c) for c in ("#dcfbff", "#51c5bd", "#ffcf82"))


def build(ctx: BuildContext) -> Scene:
    """The registered timeline draws the bird."""
    return Scene("orbit", ctx.canvas, ())


def build_timeline(ctx: BuildContext) -> Timeline:
    score = Phrase.from_data(ctx.data("data/phrase.json"))
    start, end = score.start_ms, score.end_ms
    heads = score.attacks
    times = [n.time_ms for n in heads]
    # The head fruit shares the stream's attack. Each other child can
    # animate a feather without triggering another wingbeat.
    drops = [c for c in score.subdivisions if DETAIL and c.kind != "head_fruit"]
    showers = [n for n in score.sustains if DETAIL and n.kind == "shower"]
    beats = [c.time_ms for c in drops]
    pins = set(times)
    occupied = {start, end, *(round(ms) for ms in times)}
    for ms in beats:
        if round(ms) not in occupied:
            pins.add(ms)
            occupied.add(round(ms))
    anchors = tuple(at_ms(str(ms)) for ms in sorted(pins))

    def project(time):
        ms = float(time)
        u = (ms - start) / (end - start)
        yaw = 0.66 * sin(tau * u - 0.5)
        elevation = 0.87 + 0.38 * sin(tau * u - 0.6)
        bank = 0.23 * cos(2 * tau * u)
        nearby = heads[bisect_left(times, ms - 950) : bisect_right(times, ms + 170)]
        pulses = [0.0] * FEATHERS
        opening = 0.0
        flutter = 0.0
        for shower in showers:
            if shower.time_ms <= ms < shower.end_ms:
                phase = (ms - shower.time_ms) / (shower.end_ms - shower.time_ms)
                opening = max(opening, sin(pi * phase))
        for c in drops[bisect_left(beats, ms - 430) : bisect_right(beats, ms + 40)]:
            age = ms - c.time_ms
            pulse = exp(-abs(age) / (22 if age < 0 else 150))
            if c.kind == "banana":
                flutter = max(flutter, pulse)
            else:
                # A triangular wave sends a glint out and back.
                step = c.index % (2 * FEATHERS - 2)
                index = min(step, 2 * FEATHERS - 2 - step)
                weight = 0.28 if c.kind == "tiny_droplet" else 1.0
                pulses[index] = max(pulses[index], pulse * weight)

        def point(x, y, z):
            x, y = x * cos(bank) - y * sin(bank), x * sin(bank) + y * cos(bank)
            x, z = x * cos(yaw) + z * sin(yaw), z * cos(yaw) - x * sin(yaw)
            y, z = y * cos(elevation) - z * sin(elevation), z * cos(elevation) + y * sin(elevation)
            depth = 9.0 - z
            scale = 1.58 * ctx.canvas.height / depth
            return x * scale, y * scale, depth, scale

        def stroke(t):
            # The joint folds first. The outer feathers follow it.
            age = ms - t * 115
            return max(
                (exp(-abs(age - n.time_ms) / (62 if age < n.time_ms else 220)) for n in nearby),
                default=0,
            )

        nose, breast, hip = point(0, 0.18, -1.78), point(0, -0.32, -0.51), point(0, 0.06, 0.83)
        yield 0, 0, nose, breast
        yield 0, 1, breast, hip
        for side in (-1, 1):
            root = point(side * 0.22, 0.04, -0.61)
            yield 0, 3 + side, nose, root
            yield 0, 6 + side, root, hip
            yield 0, 9 + side, root, breast
            front, rear = root, hip
            for i, pulse in enumerate(pulses):
                t = (i + 1) / FEATHERS
                lift = LIFT * stroke(t)
                x = 0.22 + 3.27 * t
                y = t * (0.72 * sin(2 * tau * u + 1.1 - t) + lift) + 0.43 * sin(pi * t)
                z = -0.61 - 0.58 * sin(pi * t) + 0.64 * t * t
                joint = point(side * x, y, z)
                tip = point(
                    side * (x + 0.26 * sin(pi * t) + 0.045 * pulse),
                    y - 0.32 * sin(pi * t) - 0.18 * pulse,
                    z + 0.14 + (1 - t) ** 0.6 * (1.27 + 0.48 * sin(pi * t)) + 0.23 * pulse,
                )
                path = 1 + i + (FEATHERS if side > 0 else 0)
                yield path, 0, front, joint
                yield path, 1, joint, tip
                yield path, 2, front, tip
                yield path, 3, rear, tip
                front, rear = joint, tip

        # A shower opens the whole fan. Bananas flex alternate vanes.
        previous = None
        for i in range(7):
            k = (i - 3) / 3
            vane = point(
                k * (0.48 + 0.72 * opening),
                0.04 + 0.24 * k * k + 0.068 * flutter * cos(3 * pi * k),
                1.98 - 0.38 * k * k,
            )
            yield 0, 12 + i, hip, vane
            if previous is not None:
                yield 0, 20 + i, previous, vane
            previous = vane

    capture = sample_wireframe(
        canvas=ctx.canvas,
        during=(at_ms(start), at_ms(end)),
        project=project,
        width=0.016,
        step_ms=32,
        prefer_anchors=True,
        fidelity=Fidelity(pixel_tolerance=0.4, anchors=anchors, time_tolerance_ms=0.5),
    )
    strokes = capture.strokes("flight", pixel=ctx.asset("pixel"), fit="corridor", fit_px=FIT_PX)
    lines = tuple(
        replace(s.image, tint=SUN if s.path == 0 else ICE if s.edge < 2 else SEA) for s in strokes
    )
    return Timeline(ctx.canvas, lines)
'''

_ORBIT_TEMPLATES = {"orbit": ORBIT, "orbit-taiko": TAIKO_ORBIT, "orbit-catch": CATCH_ORBIT}
SOURCES = {"scene": SCENE, "beat-timing": BEAT_TIMING, "map-rhythm": MAP_RHYTHM}


def setup_phrase(directory: Path, revision: int, capture: JsonObject, *, orbit: bool) -> None:
    """Save the editable phrase and its original capture."""
    from beatwright.project.assets import import_image_bytes

    data = directory / "data"
    data.mkdir()
    sources = directory / "sources"
    sources.mkdir(exist_ok=True)
    (sources / "rhythm.json").write_text(json.dumps(capture, indent=2) + "\n", encoding="utf-8")
    (data / "phrase.json").write_text(
        json.dumps(capture["phrase"], indent=2) + "\n", encoding="utf-8"
    )
    if not orbit:
        return
    pixel = io.BytesIO()
    Image.new("RGBA", (1, 1), "white").save(pixel, "PNG")
    import_image_bytes(directory, revision, "pixel", pixel.getvalue(), source_name="pixel.png")


def scaffold_source(template: str) -> str:
    """Resolve the template before creating any project files."""
    source = SOURCES.get("beat-timing" if template == "bars" else template)
    if source is None:
        source = _ORBIT_TEMPLATES.get(template)
    if source is None:
        raise ValueError(f"Unknown template {template}")
    return source


def write_scaffold(directory: Path, source: str) -> None:
    """Write the scene module and ignore file for one template."""
    (directory / "scenes" / "main.py").write_text(source, encoding="utf-8")
    (directory / ".gitignore").write_text(
        "build/\n.cache/\nplayback/\n.transaction.json\n.project.backup.json\n"
        ".lyrics.backup.json\n",
        encoding="utf-8",
    )
