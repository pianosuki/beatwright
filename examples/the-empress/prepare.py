"""Prepare The Empress from its original .osz, included artwork and reviewed lyrics."""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

from PIL import Image

from beatwright.imports.beatmap import read_mapset_media

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "template"
ARTWORK = HERE / "artwork"
BEATMAP_ID = 5071829
AUDIO_BYTES = 6950411
AUDIO_SHA256 = "224cb05eb4fe1f74ba20efda0ea646dd56f9d1d77d1d5164bc4c296bec1f2768"
NUMBER_PRECISION = 3
FONTS = (
    ("metalmania", "metalmania/MetalMania-Regular.ttf"),
    ("cinzel-bold", "cinzeldecorative/CinzelDecorative-Bold.ttf"),
    ("cinzel-black", "cinzeldecorative/CinzelDecorative-Black.ttf"),
)


def copy_scenes(template: Path, destination: Path) -> None:
    """Copy the full scene package."""
    for path in sorted((template / "scenes").glob("*.py")):
        shutil.copyfile(path, destination / "scenes" / path.name)
    shutil.copytree(template / "scenes" / "score", destination / "scenes" / "score")


def timing_document(csv_text: str) -> dict[str, object]:
    """Convert the reviewed cue table into the explicit timing import format."""
    import csv
    import io

    phrases: list[list[dict[str, object]]] = []
    current: str | None = None
    for row in csv.DictReader(io.StringIO(csv_text)):
        if row["line_id"] != current:
            phrases.append([])
            current = row["line_id"]
        phrases[-1].append(
            {
                "text": row["word"],
                "onset_ms": int(row["start_ms"]),
                "release_ms": int(row["end_ms"]),
            }
        )
    return {"schema_version": 1, "phrases": phrases}


def visible_extent(image: Image.Image) -> list[float]:
    """Visible diameter from the image centre, in design pixels."""
    alpha = image.convert("RGBA").getchannel("A")
    box = alpha.point(lambda value: 255 if value >= 16 else 0).getbbox()
    if box is None:
        return [0.0, 0.0]
    return [
        2 * max(image.width / 2 - box[0], box[2] - image.width / 2),
        2 * max(image.height / 2 - box[1], box[3] - image.height / 2),
    ]


def visible_radius(image: Image.Image, opacity: float) -> float:
    """Largest centre distance whose alpha survives the opacity threshold."""
    alpha = image.convert("RGBA").getchannel("A")
    values = alpha.tobytes()
    threshold = 16 / opacity
    width, height = image.size
    best = 0.0
    for y in range(height):
        row = y * width
        for x in range(width):
            if values[row + x] >= threshold:
                best = max(best, math.hypot(x - width / 2, y - height / 2))
    return best


def apple_extent(textures: Path, base: float) -> float:
    """Return the largest visible apple radius plus the bullet spawn clearance."""
    extent = 0.0
    for name, mult, opacity in (
        ("apple-aura.png", 1.16, 0.38),
        ("apple-outline.png", 1.13, 0.55),
        ("apple-outline.png", 1.06, 0.8),
        ("apple-fill.png", 1.0, 0.75),
    ):
        with Image.open(textures / name) as opened:
            radius = visible_radius(opened.convert("RGBA"), opacity)
        extent = max(extent, radius * base * mult)
    return extent + 3


def downscale(path: Path, scale: float) -> None:
    """Halve the delivered texture. The scene compensates through its scale track."""
    if scale == 1.0:
        return
    with Image.open(path) as opened:
        size = (max(1, round(opened.width * scale)), max(1, round(opened.height * scale)))
        resized = opened.convert("RGBA").resize(size, Image.Resampling.LANCZOS)
    if path.suffix.lower() in {".jpg", ".jpeg"}:
        resized.convert("RGB").save(path, quality=92, subsampling=0)
    else:
        resized.save(path, optimize=True, compress_level=9)


def prepare(
    source: Path, destination: Path, *, compile_timeline: bool, texture_scale: float = 0.5
) -> None:
    """Create the example project at the destination."""
    from beatwright.build import compile_timeline as compile_project
    from beatwright.build import configure_scenes, configure_timeline_build
    from beatwright.project import (
        add_track,
        import_timing,
        init_project,
        put_output_profile,
        put_tempo_map,
        relink_audio,
    )
    from beatwright.project.assets import import_font, import_images

    if destination.exists() and any(destination.iterdir()):
        raise ValueError("Choose an empty destination directory")
    media = read_mapset_media(
        source, beatmap_id=BEATMAP_ID, audio_bytes=AUDIO_BYTES, audio_sha256=AUDIO_SHA256
    )
    tempo = media.tempo
    with tempfile.TemporaryDirectory(prefix="empress-prepare-") as scratch:
        work = Path(scratch)
        project = init_project(destination, "UNDEAD CORPORATION - The Empress", tempo=tempo)
        audio_path = media.write_to(destination)
        revision = int(relink_audio(destination, project["revision"], audio_path)["revision"])
        receipt = put_tempo_map(
            destination,
            revision,
            tempo,
            "Uninherited timing points from the original .osu",
        )
        revision = int(receipt["revision"])
        for font_id, relative in FONTS:
            receipt = import_font(destination, revision, font_id, TEMPLATE / "fonts" / relative)
            revision = int(receipt["revision"])

        sys.path.insert(0, str(TEMPLATE))
        from scenes import assets_gen, lyric_layout, score  # type: ignore[import-not-found]
        from scenes import lyric_lights as lights

        score.validate()
        generated = work / "textures"
        assets_gen.generate(ARTWORK, generated)
        lyric_words = lyric_layout.word_table(
            list(
                csv.DictReader(
                    io.StringIO((TEMPLATE / "data" / "lyric_cues.csv").read_text(encoding="utf-8"))
                )
            ),
            list(
                csv.DictReader(
                    io.StringIO(
                        (TEMPLATE / "data" / "lyric_phrases.csv").read_text(encoding="utf-8")
                    )
                )
            ),
            TEMPLATE / "fonts",
        )
        lyric_lights = lights.light_records(lyric_words, score.LINES, TEMPLATE / "fonts", generated)
        sources = {path.name: path for path in generated.iterdir()}
        staged = work / "artwork"
        staged.mkdir()
        for path in ARTWORK.iterdir():
            if path.suffix.lower() in {".png", ".jpg"}:
                shutil.copyfile(path, staged / path.name)
                sources.setdefault(path.name, staged / path.name)
        solo = json.loads((TEMPLATE / "data" / "solo.json").read_text(encoding="utf-8"))
        geometry = {
            "apple_extent": apple_extent(generated, float(solo["apple"]["base_scale"])),
        }
        panels = assets_gen.panel_records()
        sizes: dict[str, dict[str, list[float]]] = {}
        for name in sorted(sources):
            path = sources[name]
            with Image.open(path) as opened:
                image = opened.convert("RGBA")
                design = [float(image.width), float(image.height)]
                visible = visible_extent(image)
            downscale(path, texture_scale)
            with Image.open(path) as opened:
                shipped = [float(opened.width), float(opened.height)]
            sizes[Path(name).stem] = {"design": design, "shipped": shipped, "visible": visible}
        receipt = import_images(
            destination, revision, ((Path(name).stem, sources[name]) for name in sorted(sources))
        )
        revision = int(receipt["revision"])
        sys.path.remove(str(TEMPLATE))

        receipt = add_track(destination, revision, "Lead", "#e55f44", "lead")
        revision = int(receipt["revision"])
        timing = work / "timing.json"
        timing.write_text(
            json.dumps(timing_document((TEMPLATE / "data" / "lyric_cues.csv").read_text())),
            encoding="utf-8",
        )
        receipt = import_timing(destination, revision, str(receipt["track"]["id"]), timing)
        revision = int(receipt["revision"])

        copy_scenes(TEMPLATE, destination)
        (destination / "data").mkdir(exist_ok=True)
        (destination / "data" / "texture_sizes.json").write_text(
            json.dumps(sizes, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        (destination / "data" / "lyric_words.json").write_text(
            json.dumps(lyric_words, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        (destination / "data" / "lyric_lights.json").write_text(
            json.dumps(lyric_lights, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        (destination / "data" / "solo_geometry.json").write_text(
            json.dumps(geometry, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        (destination / "data" / "panels.json").write_text(
            json.dumps(panels, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        for name in (
            "lyric_cues.csv",
            "lyric_phrases.csv",
            "sections.csv",
            "solo_chord_events.csv",
            "solo.json",
            "character.json",
            "map-anchors.json",
            "lyrics_final.txt",
        ):
            shutil.copyfile(TEMPLATE / "data" / name, destination / "data" / name)

        receipt = put_output_profile(
            destination, revision, "osu", {"number_precision": NUMBER_PRECISION}
        )
        revision = int(receipt["revision"])
        scenes = configure_scenes(
            destination,
            revision,
            ["scenes.empress"],
            input_bytes=256 * 1024 * 1024,
            timeout_seconds=1800,
        )
        configured = configure_timeline_build(destination, scenes["revision"], "scenes.empress")
        if compile_timeline:
            compile_project(destination, configured["revision"])


def main() -> None:
    """Prepare the example from the original mapset selected on the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Original The Empress .osz from osu!")
    parser.add_argument("destination", type=Path, help="New example project directory")
    parser.add_argument(
        "--compile", action="store_true", help="Compile the native timeline after setup"
    )
    parser.add_argument(
        "--texture-scale",
        type=float,
        default=0.5,
        help="Delivered texture scale; the scene compensates to the design size",
    )
    arguments = parser.parse_args()
    try:
        prepare(
            arguments.source.resolve(),
            arguments.destination.resolve(),
            compile_timeline=arguments.compile,
            texture_scale=arguments.texture_scale,
        )
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
