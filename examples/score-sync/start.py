"""Create and compile the full Score Sync project."""

from __future__ import annotations

import argparse
import shlex
import sys
from fractions import Fraction
from pathlib import Path

from template.scenes.score import BPM, DURATION_MS

HERE = Path(__file__).resolve().parent


def _check_installation() -> None:
    """Check the actual Geomotif pose and native projector before creating files."""
    try:
        from template.scenes.animation import projection

        from beatwright.author import Canvas, at_ms
        from beatwright.author.spatial import sample_wireframe

        sample_wireframe(
            canvas=Canvas(960, 540),
            during=(at_ms(0), at_ms(1)),
            project=projection(Fraction(DURATION_MS)),
            width=0.031,
        )
    except (ImportError, AttributeError, TypeError) as error:
        install = (
            "python -m pip install -r requirements.txt"
            if (HERE / "requirements.txt").is_file()
            else 'python -m pip install "beatwright[engine]" geomotif==1.4.0'
        )
        raise ValueError(
            f"Score Sync needs Beatwright with its engine and Geomotif 1.4.0. "
            f"Run `{install}` in this environment ({error})."
        ) from error


def create_project(directory: Path, *, paths: bool = False) -> int:
    """Generate local media and configure a new project for the selected timeline."""
    from prepare import prepare_media

    from beatwright.build import configure_scenes, configure_timeline_build
    from beatwright.project import init_project, relink_audio
    from beatwright.project.assets import import_image
    from beatwright.project.clock import TempoChange

    source = (HERE / "template/scenes/animation.py").read_bytes()
    if paths:
        source = source.replace(b"NATIVE_PATHS = False", b"NATIVE_PATHS = True", 1)
    directory.mkdir(parents=True)
    tempo = [TempoChange(Fraction(0), Fraction(60_000, BPM))]
    project = init_project(directory, "Score Sync", tempo=tempo, scaffold=True)
    media = directory / "media"
    prepare_media(media)
    audio = relink_audio(directory, project["revision"], media / "score.wav")
    pixel = import_image(directory, audio["revision"], "pixel", media / "pixel.png")
    (directory / "scenes/score.py").write_bytes((HERE / "template/scenes/score.py").read_bytes())
    (directory / "scenes/main.py").write_bytes(source)
    scenes = configure_scenes(directory, pixel["revision"], ["scenes.main"], timeout_seconds=180)
    timeline = configure_timeline_build(directory, scenes["revision"], "scenes.main")
    return timeline["revision"]


def main() -> int:
    """Run the starter and leave a configured project if compilation is interrupted."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="new project directory")
    parser.add_argument(
        "--paths",
        action="store_true",
        help="compile the 60 fps connected paths for preview and video",
    )
    args = parser.parse_args()
    directory = args.project.expanduser().absolute()
    try:
        if directory.exists() or directory.is_symlink():
            raise ValueError(f"Choose a new project directory. Already exists: {directory}")
        _check_installation()
        from beatwright.build import compile_timeline

        revision = create_project(directory, paths=args.paths)
        shown = shlex.quote(str(directory))
        print(
            "Compiling the camera motion. If interrupted, resume with\n"
            f"  beatwright timeline compile {shown} --revision current",
            flush=True,
        )
        compile_timeline(directory, revision)
    except (OSError, ValueError) as error:
        print(f"Score Sync: {error}", file=sys.stderr)
        return 1
    dimensions = (
        "--width 1280 --height 720 --fps 60" if args.paths else "--width 960 --height 540 --fps 30"
    )
    print(
        f"Render the score with\n"
        f"  beatwright build video {shown} --output {shlex.quote(str(directory / 'build/video'))} "
        f"{dimensions} --end-ms {DURATION_MS}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
