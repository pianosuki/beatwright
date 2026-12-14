"""Read-only validation and ordered resource inventory for captured scene sets."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Self

from beatwright.model import JsonObject

if TYPE_CHECKING:
    from beatwright.runtime.scene import ImageAsset, ValidatedDrawScene


@dataclass(frozen=True)
class ValidatedSceneSet:
    """Validated draw scenes and their unique resources in encounter order."""

    draws: Mapping[str, ValidatedDrawScene]
    assets: Mapping[str, ImageAsset]
    sources: Mapping[str, str]

    def to_report(self: Self) -> dict[str, int]:
        """Count scene resources and charge shared assets once by digest."""
        return {
            "scene_count": len(self.draws),
            "drawable_count": sum(len(scene.rects) for scene in self.draws.values()),
            "unique_assets": len(self.assets),
            "decoded_pixels": sum(a.pixel_width * a.pixel_height for a in self.assets.values()),
            "reference_source_bytes": sum(
                len(body.encode("utf-8")) for body in self.sources.values()
            ),
        }


def validate_scene_set(scenes: Mapping[str, JsonObject]) -> ValidatedSceneSet:
    """Validate a captured scene set and admit its aggregate resources."""
    from beatwright.model.text_runs import admit_text_run_set
    from beatwright.runtime.scene import drawable_assets, validate_draw_scene

    draw_names = [
        name for name, scene in scenes.items() if scene.get("format") == "beatwright.draw_scene"
    ]
    if draw_names and (len(draw_names) != len(scenes) or len(draw_names) > 4):
        raise ValueError(
            "Shared-engine builds require one to four draw scenes and cannot mix scene formats yet"
        )
    draws = {name: validate_draw_scene(scenes[name]) for name in draw_names}
    if draws:
        admit_text_run_set(
            [
                tuple(
                    getattr(row, "text_run")  # noqa: B009 - only affine drawables carry it
                    for row in scene.rects
                    if getattr(row, "text_run", None) is not None
                )
                for scene in draws.values()
            ]
        )
    assets: dict[str, ImageAsset] = {}
    sources: dict[str, str] = {}
    for name, scene in draws.items():
        for row in scene.rects:
            for asset in drawable_assets(row):
                digest = asset.capture_sha256
                previous = assets.get(digest)
                if previous is not None and (previous.pixel_width, previous.pixel_height) != (
                    asset.pixel_width,
                    asset.pixel_height,
                ):
                    raise ValueError("Captured image descriptors disagree within the scene set")
                assets[digest] = asset
        sources.update(scenes[name].get("reference_sources", {}).get("sources", {}))
    if sum(a.pixel_width * a.pixel_height for a in assets.values()) > 16 * 1024 * 1024:
        raise ValueError("Shared-engine image set exceeds 16 Mi-pixels decoded")
    if sum(len(body.encode("utf-8")) for body in sources.values()) > 16 * 1024 * 1024:
        raise ValueError("Reference scene-set source records exceed 16 MiB")
    return ValidatedSceneSet(
        MappingProxyType(draws), MappingProxyType(assets), MappingProxyType(sources)
    )
