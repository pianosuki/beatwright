"""Build deterministic source archives of Beatwright examples."""

from __future__ import annotations

import argparse
import json
import zipfile
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from check_release_assets import EDGE_INPUTS, digest
from check_release_assets import main as check_assets
from check_version import version

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ("the-empress", "edge-of-the-world", "score-sync")
EXAMPLE = ROOT / "examples" / "the-empress"
EMPRESS_SOURCES = (
    "README.md",
    "prepare.py",
    "inputs.json",
    "template/scenes/assets_gen.py",
    "template/scenes/character.py",
    "template/scenes/clock.py",
    "template/scenes/core.py",
    "template/scenes/currents.py",
    "template/scenes/effects.py",
    "template/scenes/empress.py",
    "template/scenes/ending.py",
    "template/scenes/energy.py",
    "template/scenes/lyric_layers.py",
    "template/scenes/lyric_layout.py",
    "template/scenes/lyric_lights.py",
    "template/scenes/lyric_model.py",
    "template/scenes/lyric_motion.py",
    "template/scenes/lyrics.py",
    "template/scenes/motion.py",
    "template/scenes/panels.py",
    "template/scenes/particles.py",
    "template/scenes/patterns.py",
    "template/scenes/pulses.py",
    "template/scenes/score/__init__.py",
    "template/scenes/score/layout.py",
    "template/scenes/score/lines.py",
    "template/scenes/score/motion.py",
    "template/scenes/score/presentation.py",
    "template/scenes/score/records.py",
    "template/scenes/solo.py",
    "template/scenes/solo_particles.py",
)
EDGE = ROOT / "examples" / "edge-of-the-world"
SCORE_SYNC = ROOT / "examples" / "score-sync"
SCORE_SYNC_SOURCES = (
    "README.md",
    "start.py",
    "prepare.py",
    "preview_bar.py",
    "camera.md",
    "template/scenes/animation.py",
    "template/scenes/score.py",
    "check_projection.py",
    "measure.py",
    "paths.py",
)
# List archive inputs explicitly to exclude local songs, maps, renders and
# extension builds, including files beside the example sources.
EDGE_SOURCES = (
    "prepare.py",
    "README.md",
    "film.md",
    "storyboard.md",
    "inputs.json",
    "storyboard/__init__.py",
    "storyboard/__main__.py",
    "storyboard/_choir_light.py",
    "storyboard/_choir_stone.py",
    "storyboard/_current_collector.py",
    "storyboard/_current_pool.py",
    "storyboard/_current_water.py",
    "storyboard/_street_bridge.py",
    "storyboard/_street_credits.py",
    "storyboard/_street_features.py",
    "storyboard/_street_terraces.py",
    "storyboard/choir.py",
    "storyboard/compose.py",
    "storyboard/crossing_bottle.py",
    "storyboard/crossing_camera.py",
    "storyboard/crossing_knot.py",
    "storyboard/crossing_sky.py",
    "storyboard/current.py",
    "storyboard/emitter.py",
    "storyboard/figures.py",
    "storyboard/fire.py",
    "storyboard/lights.py",
    "storyboard/meridian.py",
    "storyboard/policy.py",
    "storyboard/project.py",
    "storyboard/rim_camera.py",
    "storyboard/rim_disk.py",
    "storyboard/rim_gate.py",
    "storyboard/seam.py",
    "storyboard/shots.py",
    "storyboard/streets.py",
    "storyboard/textures.py",
    "film/__init__.py",
    "film/__main__.py",
    "film/_fault_data.py",
    "film/accent.py",
    "film/basin.py",
    "film/bridge.py",
    "film/brush.py",
    "film/check.py",
    "film/citypen.py",
    "film/cityview.py",
    "film/crossing.py",
    "film/district.py",
    "film/fault.py",
    "film/first.py",
    "film/gate.py",
    "film/glass.py",
    "film/ground.py",
    "film/illumination.py",
    "film/inlet.py",
    "film/lamp.py",
    "film/launch.py",
    "film/masonry.py",
    "film/metropolis.py",
    "film/outlet.py",
    "film/render.py",
    "film/reversal.py",
    "film/rim.py",
    "film/riverbed.py",
    "film/sanctuary.py",
    "film/scenery.py",
    "film/score.py",
    "film/second.py",
    "film/shot.py",
    "film/signature.py",
    "film/sky.py",
    "film/space.py",
    "film/stone.py",
    "film/streets.py",
    "film/trefoil.py",
    "film/wake.py",
    "film/water.py",
)
FIXED_TIME = (1980, 1, 1, 0, 0, 0)
GEOMOTIF_VERSION = "1.4.0"
GEOMOTIF_WHEEL_SHA256 = "377d18fcfbcea6819538775004cf65fc65f265bf40447cb022372693afbe6c23"


def camera_requirements() -> bytes:
    """Pin the experimental geometry API used for the reference frames."""
    return f"beatwright[engine]=={version()}\ngeomotif=={GEOMOTIF_VERSION}\n".encode("ascii")


def edge_files(inputs: tuple[str, ...]) -> list[tuple[Path, str]]:
    """Return the standalone guide, code, data and license for the film."""
    return standalone_files(EDGE, (*EDGE_SOURCES, *inputs))


def standalone_files(directory: Path, names: tuple[str, ...]) -> list[tuple[Path, str]]:
    """Select the named example inputs and their license without following links."""
    members = []
    for file, notice in (
        (ROOT / "LICENSE", "LICENSE"),
        (directory / "credits.md", "THIRD-PARTY-NOTICES.md"),
    ):
        if not file.is_file() or file.resolve() != file:
            raise ValueError(f"Missing or linked notice at {notice}")
        members.append((file, notice))
    for name in names:
        source = directory / name
        if (
            not source.is_relative_to(directory)
            or not source.is_file()
            or source.resolve() != source
        ):
            raise ValueError(f"Missing source or symbolic link in the example at {name}")
        members.append((source, name))
    return members


def write_archive(output: Path, example: str, files: list[tuple[Path, str]]) -> None:
    """Stage the ZIP and sidecar before replacing any previous outputs."""
    sidecar = output.with_suffix(".zip.sha256")
    with TemporaryDirectory(prefix=".example-", dir=output.parent) as temporary:
        staged = Path(temporary) / output.name
        checksum = staged.with_suffix(".zip.sha256")
        with zipfile.ZipFile(staged, "w", zipfile.ZIP_DEFLATED) as archive:

            def write(member: str, content: bytes) -> None:
                name = PurePosixPath(example) / member
                info = zipfile.ZipInfo(name.as_posix(), FIXED_TIME)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                archive.writestr(info, content)

            for path, member in files:
                write(member, path.read_bytes())
            if example in {"edge-of-the-world", "score-sync"}:
                write("requirements.txt", camera_requirements())
        checksum.write_text(f"{digest(staged)}  {output.name}\n", encoding="ascii")
        staged.replace(output)
        checksum.replace(sidecar)


def main() -> int:
    """Check the pinned inputs, then write each requested archive and checksum."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument(
        "--example",
        action="append",
        choices=EXAMPLES,
        help="example to archive, repeat to select multiple (default: all)",
    )
    args = parser.parse_args()
    return build_archives(args.output.resolve(), tuple(args.example or EXAMPLES))


def build_archives(directory: Path, examples: tuple[str, ...] = EXAMPLES) -> int:
    """Build requested examples from the same source lists as the release check."""
    if set(examples) - {"score-sync"} and check_assets() != 0:
        return 1
    members: dict[str, list[tuple[Path, str]]] = {}
    for example in dict.fromkeys(examples):
        if example == "score-sync":
            members[example] = standalone_files(SCORE_SYNC, SCORE_SYNC_SOURCES)
        elif example == "edge-of-the-world":
            members[example] = edge_files(EDGE_INPUTS)
        elif example == "the-empress":
            inputs = json.loads((EXAMPLE / "inputs.json").read_bytes())["files"]
            members[example] = standalone_files(EXAMPLE, (*EMPRESS_SOURCES, *sorted(inputs)))
        else:
            raise ValueError(f"Unknown example {example}")
    workspace_version = version()
    directory.mkdir(parents=True, exist_ok=True)
    for example, files in members.items():
        output = directory / f"beatwright-{example}-{workspace_version}.zip"
        write_archive(output, example, files)
        print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
