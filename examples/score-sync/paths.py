"""Render one Score Sync frame or stream the full monochrome video."""

from __future__ import annotations

import argparse
import sys
from fractions import Fraction
from pathlib import Path

from template.scenes.animation import path_drawing
from template.scenes.score import DURATION_MS

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import capture_paths

CANVAS = Canvas(960, 540)
DURATION = DURATION_MS
project = path_drawing(Fraction(DURATION))


def main() -> None:
    """Write a new PGM file or send gray8 frames to an encoder."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, help="new PGM file")
    parser.add_argument("--ms", type=int, help=f"time in milliseconds (0-{DURATION})")
    parser.add_argument(
        "--stream", action="store_true", help="write 1280x720 gray8 frames at 60 fps to stdout"
    )
    args = parser.parse_args()
    if args.stream:
        if args.output is not None or args.ms is not None or sys.stdout.isatty():
            parser.error("pipe --stream to an encoder without --ms or a PGM filename")
        clip = capture_paths(project, canvas=CANVAS, during=(at_ms(0), at_ms(DURATION)), fps=60)
        for pixels in clip.video_frames(width=1280):
            sys.stdout.buffer.write(pixels)
        return
    if args.output is None:
        parser.error("supply a new PGM filename or use --stream")
    start = 0 if args.ms is None else args.ms
    if not 0 <= start <= DURATION:
        parser.error(f"--ms must be between 0 and {DURATION}")
    clip = capture_paths(project, canvas=CANVAS, during=(at_ms(start), at_ms(start + 1)), fps=1)
    pixels = clip.render(clip.times[0], width=1280)
    with args.output.open("xb") as output:
        output.write(b"P5\n1280 720\n255\n")
        output.write(pixels)


if __name__ == "__main__":
    main()
