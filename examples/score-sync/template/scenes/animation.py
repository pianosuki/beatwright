"""Animate a spiral pool and a dome from the same score as the soundtrack."""

from __future__ import annotations

import math
from collections.abc import Callable
from fractions import Fraction

from geomotif.motifs import PoincarePentagons, SpiralArray
from geomotif.spatial import Camera, Design3, Path3, lift

from beatwright.author import BuildContext, Fidelity, Scene, Timeline, at_ms
from beatwright.author.paths import (
    PathFrame,
    PathTimeline,
    WorldStroke,
    capture_paths,
    path_timeline,
)
from beatwright.author.spatial import WorldProjection, wireframe

from .score import ATTACKS, BEATS, MELODY

NATIVE_PATHS = False
WIDTH = 0.031
STEP_MS = 100
ADAPTIVE_PX = 0.5
FIT_PX = 0.65
# Maximum sideways camera angle in radians.
ORBIT_SWEEP = 0.84


def build(ctx: BuildContext) -> Scene:
    """Use the compiled timeline for delivery."""
    return Scene("score-sync", ctx.canvas, ())


def phrasing(beat: float) -> tuple[float, float]:
    """Blend the motion of neighboring notes into one traveling wave."""
    height = glint = 0.0
    for t, pitch, gain in MELODY:
        dt = beat - float(t)
        if not -0.50 < dt < 1.8:
            continue
        envelope = gain * math.exp(-(((dt - 0.085) / (0.18 if dt < 0.085 else 0.43)) ** 2))
        height += envelope * (pitch - 52) / 70
        glint += envelope * math.sin(0.44 * pitch) * 0.48
    return (math.tanh(height), math.tanh(glint))


def world(duration: Fraction) -> Callable[[Fraction], tuple[Camera, Design3]]:
    """Build the fixed geometry once and return the camera and moving paths at each sample."""
    pool = SpiralArray(start_radius=9, end_radius=3.1, theta_span=2.6, resolution=14).build()
    disk = PoincarePentagons(cutoff=0.89, subdivisions=2).build()
    vault = lift(disk, plane="xz").transformed(lambda p: (3.1 * p[0], 0, 3.1 * p[2]))
    rims = Design3(
        tuple(
            Path3(
                tuple(
                    (r * math.cos(i * math.tau / 64), 0, r * math.sin(i * math.tau / 64))
                    for i in range(64)
                ),
                closed=True,
            )
            for r in (3.1, 3.24)
        )
    )

    def pose(ms: Fraction) -> tuple[Camera, Design3]:
        t = float(ms / duration)
        theta = t * math.tau
        # The camera completes a full cycle while the notes ring out.
        tilt = 0.31 + 1.20 * math.sin(math.pi * t) ** 2
        azimuth = ORBIT_SWEEP * math.sin(theta)
        radial = 13.5 * math.cos(tilt)
        eye = (radial * math.sin(azimuth), 13.5 * math.sin(tilt), -radial * math.cos(azimuth))
        camera = Camera(eye=eye, target=(0, 0.65, 0), focal=665, roll=0.18 * math.sin(theta))
        pulse, tilt_wave = phrasing(BEATS * t)

        def ripple(j: int, u: float) -> float:
            wave = math.cos(j * math.pi / 2 + u * 8 - 2 * theta + 0.22 * tilt_wave)
            return (1 - u) * (1.05 * wave + 0.48 * pulse)

        surface = lift(pool, plane="xz", height=ripple)
        crown = vault.transformed(
            lambda p: (p[0], (3.45 + 0.35 * pulse) * (1 - (p[0] ** 2 + p[2] ** 2) / 3.1**2), p[2])
        )
        return camera, Design3((*surface.paths, *crown.paths, *rims.paths))

    return pose


def projection(duration: Fraction) -> WorldProjection:
    """Preserve source indices in the sprite timeline."""
    pose = world(duration)

    def view(ms: Fraction) -> tuple[Camera, tuple[Path3, ...]]:
        camera, drawing = pose(ms)
        return camera, drawing.paths

    return WorldProjection(view)


def path_drawing(duration: Fraction) -> Callable[[Fraction, PathFrame], None]:
    """Project the same drawing as connected strokes for the film."""
    pose = world(duration)

    def draw(t: Fraction, frame: PathFrame) -> None:
        camera, drawing = pose(t)
        strokes = (
            WorldStroke(f"vault/{i}", p.points, width=WIDTH, closed=p.closed)
            for i, p in enumerate(drawing.paths)
        )
        frame.project(camera, strokes, response="bright")

    return draw


def build_timeline(ctx: BuildContext) -> Timeline | PathTimeline:
    """Follow one orbit and keep each attack on its exact beat."""
    beats = tuple(ctx.offset_beats(at_ms(0), i) for i in (*ATTACKS, Fraction(BEATS)))
    duration = beats[-1].resolve()
    if NATIVE_PATHS:
        clip = capture_paths(
            path_drawing(duration),
            canvas=ctx.canvas,
            during=(beats[0], beats[-1]),
            fps=60,
            anchors=beats,
        )
        return path_timeline(clip)
    policy = Fidelity(pixel_tolerance=0.36, anchors=beats, time_tolerance_ms=0.5)
    lines = wireframe(
        "vault",
        canvas=ctx.canvas,
        pixel=ctx.asset("pixel"),
        during=(beats[0], beats[-1]),
        project=projection(duration),
        width=WIDTH,
        step_ms=STEP_MS,
        adaptive_px=ADAPTIVE_PX,
        fit="corridor",
        fit_px=FIT_PX,
        fidelity=policy,
    )
    return Timeline(ctx.canvas, lines)
