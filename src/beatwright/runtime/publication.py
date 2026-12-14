"""Published build data used to bind captured resources."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Protocol, Self, runtime_checkable

from beatwright.model import JsonObject
from beatwright.model.publication import PngRelation, ProducerRelation

if TYPE_CHECKING:
    from pathlib import Path

    from beatwright.runtime.resources import ValidatedSceneSet
    from beatwright.runtime.scene import NativeDrawSession


@runtime_checkable
class PublishedBuild(Protocol):
    """Publication data and scene access required by capture bindings."""

    id: str
    root: Path
    _draw_lock: threading.RLock
    _draw_sessions: dict[str, NativeDrawSession]
    _engine_json: bytes
    _scene_order: tuple[str, ...]
    _verified_png_relations: tuple[PngRelation, ...]
    _verified_text_relations: tuple[ProducerRelation, ...]
    _verified_path_relations: tuple[ProducerRelation, ...]

    @property
    def draw_resources(self: Self) -> ValidatedSceneSet:
        """Return the validated scene set the publication carries."""
        ...

    def scenes(self: Self) -> dict[str, JsonObject]:
        """Decode the scene records in compilation order."""
        ...
