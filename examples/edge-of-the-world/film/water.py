"""Draw the moving water in Python or request one batch from a Rust extension."""

from __future__ import annotations

import argparse
import importlib
import math
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from time import perf_counter
from typing import cast

from geomotif.spatial import Camera

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import PathClip, PathFrame, WorldStroke, capture_paths

type Point = tuple[float, float, float]
type Profile = tuple[float, float, bool]
type Rail = tuple[tuple[Point, ...], tuple[float, ...]]
type Batch = Callable[[float, float, float, tuple[Profile, ...]], tuple[Rail, ...]]
ALL = tuple(range(-17, 18))


def smooth(x: float) -> float:
    """Ease a fraction between zero and one."""
    u = max(0.0, min(1.0, x))
    return u * u * (3 - 2 * u)


def python_batch(
    seconds: float, start: float, gain: float, profiles: tuple[Profile, ...]
) -> tuple[Rail, ...]:
    """Sample each polyline once. Its last vertex has no outgoing edge."""
    rails = []
    for u, flare, major in profiles:
        points = []
        light = []
        for k in range(106):
            z = start + k * 0.5
            a = math.sin(0.52 * z - seconds * 1.67 + u * 3.1)
            b = math.sin(0.27 * z + seconds * 0.81 + u * 4.5)
            x = 3.3 * math.sin(0.11 * z) + u * (6.5 + 1.8 * b)
            y = -0.68 + 0.49 * a + 0.27 * b + flare * (2.1 + 3 * a + 1.6 * b)
            points.append((x, y, z))
            if k < 105:
                shine = 0.31 + 0.3 * math.sin(z * 0.41 - seconds + u * 4)
                value = 0.88 if major else 0.28 + shine * 0.6
                light.append(gain * (value * smooth(((z - start) - 53) / -33)))
        rails.append((tuple(points), tuple(light)))
    return tuple(rails)


def rust_batch() -> Batch:
    """Load Rust on request. Stop if the import fails or the build is incompatible."""
    try:
        extension = importlib.import_module("wake_rails")
    except ModuleNotFoundError as exc:
        if exc.name != "wake_rails":
            raise
        raise RuntimeError("Install the example's river wheel or run without --rust") from exc
    if getattr(extension, "BATCH_VERSION", None) != 1 or not callable(
        getattr(extension, "batch", None)
    ):
        raise RuntimeError("Expected wake_rails batch interface version 1")
    return cast(Batch, extension.batch)


def water(
    batch: Batch, seconds: float, start: float, gain: float = 1.0, indices: tuple[int, ...] = ALL
) -> tuple[WorldStroke, ...]:
    """Use the selected rails and styles for either water provider."""
    profiles = tuple((i / 17, (i / 17) ** 4, i % 8 == 0) for i in indices)
    geometry = batch(seconds, start, gain, profiles)
    result = []
    for i, (points, opacity) in zip(indices, geometry, strict=True):
        if len(points) != 106 or len(opacity) != 105:
            raise ValueError(f"Expected 106 points and 105 edge weights for rail {i}")
        result.append(
            WorldStroke(
                f"rail_m{-i}" if i < 0 else f"rail_{i}",
                points,
                2.2 if i % 8 == 0 else 0.96,
                opacity=opacity,
            )
        )
    return tuple(result)


def river(batch: Batch, start_ms: int, frames: int) -> PathClip:
    """Capture the unobstructed bend before the banks rise."""

    def draw(now: Fraction, frame: PathFrame) -> None:
        t = float(now)
        s = (t - 63877) * 0.001
        q = smooth((t - 63877) / 15000)
        z = 55 * q + s * 0.87 - 9
        camera = Camera(
            eye=(
                3.3 * math.sin(0.11 * z) + 1.9 * math.sin(0.5 * s),
                1.4 + 1.1 * math.sin(math.pi * q),
                z,
            ),
            target=(3.3 * math.sin(0.11 * (z + 11)), 0.47, z + 12),
            focal=546,
            roll=-0.14 * math.sin(q * 3 * math.pi),
        )
        frame.project(
            camera,
            water(batch, s, z),
            scale=0.75,
            reference_scale=70,
            width_bounds=(0.18, 4.5),
            response="bright",
        )

    return capture_paths(
        draw,
        canvas=Canvas(960, 540),
        during=(at_ms(start_ms), at_ms(Fraction(1000 * ((start_ms * 60) // 1000 + frames), 60))),
        fps=60,
    )


def main() -> None:
    """Save one frame or compare both providers over a second of motion."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, help="new 1280 by 720 PGM image")
    parser.add_argument("--ms", type=int, default=69000, help="frame time from 66100 to 76499 ms")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rust", action="store_true")
    mode.add_argument(
        "--compare", action="store_true", help="check every tick from 69 to 70 seconds"
    )
    args = parser.parse_args()
    if args.compare:
        if args.output or args.ms != 69000:
            parser.error("--compare takes no output or time")
        native = rust_batch()
        for name, batch in (("Python", python_batch), ("Rust", native)):
            before = perf_counter()
            clip = river(batch, 69000, 60)
            print(f"{name} capture {perf_counter() - before:.3f} s")
            if name == "Python":
                expected = clip.sha256
            elif clip.sha256 != expected:
                raise ValueError("The two providers produced different projected strokes")
        print("All 60 captured frames agree")
        return
    if not args.output or not 66100 <= args.ms < 76500:
        parser.error("supply a new PGM file and a time in [66100, 76500) ms")
    batch = rust_batch() if args.rust else python_batch
    clip = river(batch, args.ms, 1)
    pixels = clip.render(args.ms, width=1280)
    with args.output.open("xb") as out:
        out.write(b"P5\n1280 720\n255\n")
        out.write(pixels)


if __name__ == "__main__":
    main()
