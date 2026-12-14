"""Render a film still or movie, optionally with your local copy of the song."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path

from beatwright.imports.rhythm import read_rhythm

from .fault import DEFAULT_GESTURES, read_gestures
from .first import FIRST, read_first
from .gate import DUALITY as DOOR
from .gate import gate_score
from .render import render_pages
from .score import DUALITY, FIRST_GATE, launch_score, river_score
from .second import PEAK, read_peak
from .shot import END, FILM_END, START, Film


def _check_movie(
    path: Path, duration: float, audio: bool, *, width: int, height: int, fps: int
) -> None:
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,duration,start_time,width,height,r_frame_rate,nb_frames,"
            "color_space,color_range,color_transfer,color_primaries",
            "-of",
            "json",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    streams = json.loads(probe.stdout)["streams"]
    expected = {"video", "audio"} if audio else {"video"}
    if {s["codec_type"] for s in streams} != expected:
        raise ValueError("The movie is missing a stream. Check that the input contains audio.")
    video = next(s for s in streams if s["codec_type"] == "video")
    if (
        video.get("width") != width
        or video.get("height") != height
        or video.get("r_frame_rate") != f"{fps}/1"
        or int(video.get("nb_frames", 0)) != (round(duration * 1000) * fps + 999) // 1000
    ):
        raise ValueError("Unexpected movie dimensions, frame count or rate")
    if width == 3840 and (
        video.get("color_range") != "tv"
        or any(
            video.get(key) != "bt709"
            for key in ("color_space", "color_transfer", "color_primaries")
        )
    ):
        raise ValueError("The encoder did not preserve the UHD color tags")
    for stream in streams:
        if (
            abs(float(stream.get("start_time", -1))) > 0.001
            or abs(float(stream.get("duration", 0)) - duration) > 0.025
        ):
            raise ValueError("Unexpected stream length. Supply the whole track from the start.")


def _movie(
    film: Film,
    path: Path,
    start: int,
    end: int,
    draft: bool,
    song: Path | None,
    *,
    workers: int,
    rust: bool,
) -> None:
    width, height, fps = (640, 360, 30) if draft else (1280, 720, 60)
    if film.uhd:
        width, height, fps = 3840, 2160, 60
    duration = (end - start) / 1000
    tags = (
        [
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-colorspace",
            "bt709",
            "-color_range",
            "tv",
        ]
        if film.uhd
        else []
    )
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-n",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "yuv420p",
        "-s",
        f"{width}x{height}",
        "-framerate",
        str(fps),
        *tags,
        "-i",
        "pipe:0",
    ]
    if song:
        if not song.is_file():
            raise ValueError(f"Audio file missing at {song}")
        cmd.extend(
            [
                "-i",
                str(song.resolve()),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-af",
                f"atrim=start={start / 1000}:end={end / 1000},asetpts=PTS-STARTPTS",
                "-c:a",
                "aac",
                "-b:a",
                "256k",
            ]
        )
    cmd.extend(
        [
            *tags,
            "-c:v",
            "libx264",
            "-crf",
            "18" if draft else "13",
            "-preset",
            "veryfast",
            "-threads",
            "2",
            "-movflags",
            "+faststart",
            str(path),
        ]
    )
    digest = hashlib.sha256()
    with closing(render_pages(film, start, end, fps, width, workers=workers, rust=rust)) as pages:
        # Catch a bad clock, missing extension or failed first paint before starting FFmpeg.
        segment = next(pages)
        with subprocess.Popen(cmd, stdin=subprocess.PIPE) as process:
            assert process.stdin is not None
            with process.stdin as writer:
                while True:
                    at, pixels = segment
                    digest.update(pixels)
                    writer.write(pixels)
                    if (at - start) % 1000 == 0 or at == end:
                        print(f"{at} / {end} ms", flush=True)
                    del pixels, segment
                    try:
                        segment = next(pages)
                    except StopIteration:
                        break
            if status := process.wait():
                raise subprocess.CalledProcessError(status, cmd)
    _check_movie(path, duration, song is not None, width=width, height=height, fps=fps)
    print(f"Raw yuv420p SHA-256  {digest.hexdigest()}")


def main() -> None:
    """Keep the destination free of partial results, even if the encoder fails."""
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=f"Select any window in [0, {FILM_END}) ms. Use 100 ms steps for movies at either speed.",
    )
    parser.add_argument("output", type=Path, help="new .png still or .mp4 movie")
    parser.add_argument("--ms", type=int, help="exact millisecond to draw in a PNG")
    parser.add_argument("--start-ms", type=int, help=f"movie start, default {START}")
    parser.add_argument("--end-ms", type=int, help=f"exclusive movie end, default {END}")
    parser.add_argument("--audio", type=Path, help="full local track, beginning at song time zero")
    parser.add_argument(
        "--map", type=Path, help="read the selected passage from the Duality difficulty"
    )
    parser.add_argument("--rust", action="store_true", help="use the optional Rust painters")
    parser.add_argument("--workers", type=int, choices=range(1, 5), help="movie workers, default 1")
    sizes = parser.add_mutually_exclusive_group()
    sizes.add_argument(
        "--uhd", action="store_true", help="3840 by 2160 still or 60 fps BT.709 movie"
    )
    sizes.add_argument("--draft", action="store_true", help="640 by 360 at 30 fps")
    parser.add_argument(
        "--reed-height", type=float, default=1.0, help="multiply the reed height by 0 to 4"
    )
    args = parser.parse_args()
    output = args.output.absolute()
    still = output.suffix.lower() == ".png"
    if not still and output.suffix.lower() != ".mp4":
        parser.error("Choose a .png or .mp4 output")
    if still and (
        args.workers is not None
        or args.audio
        or args.start_ms is not None
        or args.end_ms is not None
        or args.draft
    ):
        parser.error("Use --audio, --start-ms, --end-ms --draft and --workers only with movies")
    if not still and args.ms is not None:
        parser.error("Use --ms only with a PNG")
    if output.exists() or output.is_symlink():
        parser.error(f"Choose a new output name. {output} already exists")
    try:
        rhythm = read_rhythm(args.map) if args.map else None
        start = (
            (69000 if args.ms is None else args.ms)
            if still
            else (START if args.start_ms is None else args.start_ms)
        )
        stop = start + 1 if still else (END if args.end_ms is None else args.end_ms)
        film = Film(
            uhd=args.uhd,
            score=river_score(rhythm) if rhythm and start < 108941 and stop > 47800 else DUALITY,
            reed_height=args.reed_height,
            arms=launch_score(rhythm)
            if rhythm and start < 108941 and stop > 103920
            else FIRST_GATE,
            peak=read_peak(rhythm) if rhythm and stop > 168877 else PEAK,
            gestures=read_gestures(rhythm)
            if rhythm and stop > 137002 and start < 247627
            else DEFAULT_GESTURES,
            gate=gate_score(rhythm) if rhythm and stop > 142627 and start < 292627 else DOOR,
            first=read_first(rhythm) if rhythm and start < 153877 and stop > 108758 else FIRST,
        )
        with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
            temp = Path(scratch) / ("frame.png" if still else "movie.mp4")
            if still:
                if args.rust:
                    film = film.accelerated()
                film.still(start, width=3840 if args.uhd else 1280).save(temp)
            else:
                _movie(
                    film,
                    temp,
                    start,
                    stop,
                    args.draft,
                    args.audio,
                    workers=args.workers or 1,
                    rust=args.rust,
                )
            output.hardlink_to(temp)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(output)


if __name__ == "__main__":
    main()
