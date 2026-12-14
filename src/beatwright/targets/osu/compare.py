"""Sample differences between native frames and independent storyboard readback."""

from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Iterator
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path

import resvg_py
from PIL import Image, ImageChops, ImageStat

from beatwright.compiler.registry import PublishedBuild, export_build
from beatwright.model import JsonObject
from beatwright.render.frames import render_build_svg
from beatwright.targets.delivery import check_osu_sources
from beatwright.targets.osu.canvas import REFERENCE_SIZE, canvas_projection, fit_native_svg
from beatwright.targets.osu.readback import _Sprite, load_delivery, render_loaded_frame


def verify_delivery_files(delivery: Path) -> tuple[Path, bytes, JsonObject]:
    """Check a delivery manifest against the files the package holds."""
    delivery = delivery.resolve()
    manifest_path = delivery / "manifest.json"
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError("osu! delivery manifest has no package files")
    for name, record in files.items():
        relative = Path(name)
        path = (delivery / relative).resolve()
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or not path.is_relative_to(delivery)
            or not isinstance(record, dict)
        ):
            raise ValueError("osu! delivery manifest has an unsafe file record")
        try:
            with path.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
        except OSError as error:
            raise ValueError(f"Missing delivery file {name}") from error
        if digest != record.get("sha256"):
            raise ValueError(f"Delivery file changed at {name}")
    return manifest_path, manifest_bytes, manifest


@contextmanager
def _comparison(
    project: Path, delivery: Path, *, time_ms: int | None = None
) -> Iterator[tuple[PublishedBuild, list[_Sprite], dict[str, Image.Image]]]:
    delivery = delivery.resolve()
    manifest_path, manifest_bytes, manifest = verify_delivery_files(delivery)
    with export_build(project) as build:
        check_osu_sources(manifest, build.inputs.signature, "comparing")
        sprites, textures = load_delivery(delivery, time_ms=time_ms)
        yield build, sprites, textures
        build.assert_current()
        if manifest_path.read_bytes() != manifest_bytes:
            raise ValueError("Delivery changed during comparison. Retry")


def _measure_frame(
    build: PublishedBuild,
    sprites: list[_Sprite],
    textures: dict[str, Image.Image],
    time_ms: int,
) -> JsonObject:
    svg = fit_native_svg(render_build_svg(build, time_ms), canvas_projection(build.project))
    source_png = resvg_py.svg_to_bytes(
        svg_string=svg, width=REFERENCE_SIZE[0], height=REFERENCE_SIZE[1]
    )
    with Image.open(io.BytesIO(source_png)) as source_image:
        source = source_image.convert("RGB")
    delivered = render_loaded_frame(sprites, textures, time_ms).convert("RGB")
    difference = ImageChops.difference(source, delivered)
    mean = ImageStat.Stat(difference).mean
    changed = sum(
        (max(pixel) if isinstance(pixel, tuple) else pixel) > 16
        for pixel in difference.get_flattened_data()
    )
    return {
        "time_ms": time_ms,
        "width": REFERENCE_SIZE[0],
        "height": REFERENCE_SIZE[1],
        "mean_absolute_rgb_error": round(sum(mean) / 3, 4),
        "pixels_over_16": changed,
        "fraction_over_16": round(changed / (REFERENCE_SIZE[0] * REFERENCE_SIZE[1]), 6),
    }


def compare_osu_frame(project: Path, delivery: Path, time_ms: int) -> JsonObject:
    """Compare captured output and storyboard playback at one millisecond time."""
    if type(time_ms) is not int:
        raise ValueError("Comparison time must be an integer millisecond")
    with _comparison(project, delivery, time_ms=time_ms) as (build, sprites, textures):
        return _measure_frame(build, sprites, textures, time_ms)


def _spread(values: list[int], count: int) -> list[int]:
    if count <= 0:
        return []
    if count >= len(values):
        return values
    if count == 1:
        return [values[len(values) // 2]]
    return [values[round(index * (len(values) - 1) / (count - 1))] for index in range(count)]


def _checkpoint_candidates(scenes: list[JsonObject]) -> tuple[set[int], set[int]]:
    cuts: set[int] = set()
    for scene in scenes:
        for item in [scene, *scene.get("drawables", ())]:
            window = item.get("exact_window")
            if window is None:
                continue
            for key in ("start", "end"):
                ratio = window[key]
                time = Fraction(int(ratio["numerator"]), int(ratio["denominator"]))
                after = -(-time.numerator // time.denominator)
                cuts.update((after - 1, after))
    if not cuts:
        raise ValueError("A scene audit needs at least one compiled scene")
    first, last = min(cuts), max(cuts)
    regular = {first + round((last - first) * index / 12) for index in range(13)}
    return cuts, regular - cuts


def audit_osu_frames(project: Path, delivery: Path, max_frames: int = 24) -> JsonObject:
    """Measure visibility cuts and regularly spaced frames within a sample cap."""
    if type(max_frames) is not int or not 2 <= max_frames <= 128:
        raise ValueError("max_frames must be an integer from 2 to 128")
    with _comparison(project, delivery) as (build, sprites, textures):
        cuts, regular = _checkpoint_candidates(list(build.scenes().values()))
        selected_cuts = _spread(sorted(cuts), max_frames)
        selected = sorted(
            [*selected_cuts, *_spread(sorted(regular), max_frames - len(selected_cuts))]
        )
        frames = [_measure_frame(build, sprites, textures, time) for time in selected]
    return {
        "frames": frames,
        "checked_count": len(frames),
        "candidate_count": len(cuts | regular),
        "visibility_cut_count": len(cuts),
        "visibility_cuts_checked": len(selected_cuts),
        "worst_mean": max(frames, key=lambda frame: frame["mean_absolute_rgb_error"]),
        "worst_changed_fraction": max(frames, key=lambda frame: frame["fraction_over_16"]),
        "average_mean_absolute_rgb_error": round(
            sum(frame["mean_absolute_rgb_error"] for frame in frames) / len(frames), 4
        ),
        "reference": "Native SVG and independent storyboard readback",
    }
