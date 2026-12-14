"""Render the opening bar with sound directly from the score."""

from __future__ import annotations

import argparse
import subprocess
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from prepare import synthesize
from template.scenes.animation import path_drawing
from template.scenes.score import BAR_MS, DURATION_MS

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import capture_paths

WIDTH, HEIGHT, FPS = 480, 270, 30


def render(output: Path) -> None:
    """Render the bar to a new MP4 without compiling a project timeline."""
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"Choose a new filename. Already exists: {output}")
    clip = capture_paths(
        path_drawing(Fraction(DURATION_MS)),
        canvas=Canvas(960, 540),
        during=(at_ms(0), at_ms(BAR_MS)),
        fps=FPS,
    )
    frames = b"".join(clip.render(time, width=WIDTH, format="yuv420p") for time in clip.times)
    with TemporaryDirectory(prefix=".score-sync-", dir=output.parent) as temporary:
        audio = Path(temporary) / "bar.wav"
        movie = audio.with_suffix(".mp4")
        synthesize(audio, opening_bar=True)
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "rawvideo",
                "-pixel_format",
                "yuv420p",
                "-video_size",
                f"{WIDTH}x{HEIGHT}",
                "-framerate",
                str(FPS),
                "-i",
                "pipe:0",
                "-i",
                str(audio),
                "-c:v",
                "libx264",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                str(movie),
            ],
            input=frames,
            check=True,
        )
        output.hardlink_to(movie)


def main() -> None:
    """Write a playable opening bar to a new file."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new MP4 filename")
    args = parser.parse_args()
    try:
        render(args.output)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Score Sync: {error}\n")
    print(f"Open {args.output} to play the opening bar.")


if __name__ == "__main__":
    main()
