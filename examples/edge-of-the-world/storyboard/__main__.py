"""Build the Edge of the World sprite delivery into a new local directory."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from film import wake
from film.check import reference_shot
from PIL import Image

from beatwright.imports.rhythm import read_rhythm

from . import shots, textures
from .compose import compose

type JsonObject = dict[str, Any]


_NAME = "Karma Fields - Edge of the World (foss).osb"


def _inspect(folder: Path, reference: JsonObject) -> tuple[dict[str, tuple[int, int]], JsonObject]:
    sizes: dict[str, tuple[int, int]] = {}
    files: JsonObject = {}
    if {p.name for p in folder.iterdir()} != set(reference):
        raise ValueError("Texture inventory differs from the reference")
    for name, expected in sorted(reference.items()):
        path = folder / name
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        with Image.open(path) as im:
            if list(im.size) != expected["size"]:
                raise ValueError(f"Unexpected texture dimensions for {name}")
            sizes[path.stem] = im.size
            rgba = hashlib.sha256(im.convert("RGBA").tobytes()).hexdigest()
        files[name] = {
            "sha256": digest,
            "bytes": path.stat().st_size,
            "rgba_sha256": rgba,
            "same_bytes": digest == expected["sha256"],
            "same_pixels": rgba == expected["rgba_sha256"],
        }
    return sizes, files


def build(
    destination: Path,
    beatmap: Path,
    *,
    workers: int = 1,
    start: int = 0,
    end: int = shots.END,
    factor: float | None = None,
    reed_height: float = 1.0,
    labels: bool = False,
) -> JsonObject:
    """Build a local candidate from the map's score. Keep the map outside the result."""
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Choose a new output directory: {destination}")
    if not 1 <= workers <= 8:
        raise ValueError("Use 1 to 8 workers")
    if not 0 <= start < end <= shots.END:
        raise ValueError(f"Select an interval between 0 and {shots.END} ms")
    if factor is not None and not 1 <= factor <= 6:
        raise ValueError("Use a factor between 1 and 6")
    wake.check_reed_height(reed_height)
    rhythm = read_rhythm(beatmap)
    reference_shot(rhythm)
    times = tuple(t for t in shots.times(rhythm) if start <= t <= end)
    if len(times) < 2:
        raise ValueError("Include at least two sample times")
    reference = json.loads(Path(__file__).with_name("reference.json").read_text(encoding="utf-8"))
    baseline = reference["storyboard"]
    upload = 3.035 if factor is None else factor
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent, prefix=".edge-") as tmp:
        folder = Path(tmp) / "candidate"
        package = folder / "package"
        package.mkdir(parents=True)
        textures.build(package / "sb")
        sizes, files = _inspect(package / "sb", reference["textures"])
        report: JsonObject = compose(
            package / _NAME,
            times,
            sizes,
            upload=upload,
            workers=workers,
            reed_height=reed_height,
            labels_path=folder / "labels.json" if labels else None,
        )
        exact = report["profile"]["sha256"] == baseline["sha256"]
        full = start == 0 and end == shots.END
        report.update(
            {
                "upload_factor": upload,
                "full_clock": full,
                "reference": baseline,
                "same_board": exact,
                "textures": files,
                "same_pixels": all(f["same_pixels"] for f in files.values()),
                "same_delivery": exact and all(f["same_bytes"] for f in files.values()),
                "storyboard_and_texture_bytes": report["profile"]["source_bytes"]
                + sum(f["bytes"] for f in files.values()),
                "filename": _NAME,
            }
        )
        (folder / "report.json").write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(f"Choose a new output directory: {destination}")
        folder.rename(destination)
    return report


def main() -> None:
    """Build a reference or an experimental cut without touching a Songs folder."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--map", required=True, type=Path, help="path to the Duality difficulty (beatmap.osu)"
    )
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument(
        "--start-ms", type=int, default=0, help="first sample to include on the song clock"
    )
    parser.add_argument(
        "--end-ms", type=int, default=shots.END, help="last sample to include on the song clock"
    )
    parser.add_argument("--factor", type=float, help="set the motion fit factor (default 3.035)")
    parser.add_argument(
        "--reed-height", type=float, default=1.0, help="multiply the reed height by 0 to 4"
    )
    parser.add_argument("--labels", action="store_true", help="write labels.json beside the report")
    parser.add_argument(
        "--verify",
        action="store_true",
        help="fail if the full board or any PNG differs from the reference",
    )
    args = parser.parse_args()
    if args.verify and (
        args.start_ms
        or args.end_ms != shots.END
        or args.factor is not None
        or args.reed_height != 1.0
    ):
        parser.error("Use --verify on a full reference build without overrides")
    try:
        result = build(
            args.output,
            args.map,
            workers=args.workers,
            start=args.start_ms,
            end=args.end_ms,
            factor=args.factor,
            reed_height=args.reed_height,
            labels=args.labels,
        )
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))
    print(args.output / "report.json")
    if not result["full_clock"]:
        print("Study on the original clock. Visits at its boundaries can differ from a full build.")
    if result["same_delivery"]:
        print("The storyboard matches the original .osb and all 40 textures.")
    elif args.verify:
        parser.error("Reference mismatch. The candidate and report are available for inspection.")
    else:
        print("Candidate differs from the reference. See the report for details.")


if __name__ == "__main__":
    main()
