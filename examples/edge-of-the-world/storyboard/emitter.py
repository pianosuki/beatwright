"""Collect projected rectangles and batch adjacent world lines in draw order."""

from __future__ import annotations

from functools import cache
from math import pi, tau
from struct import Struct
from typing import TYPE_CHECKING, Self

from beatwright.targets.osu.beams import BeamProjector

if TYPE_CHECKING:
    from film.space import Point3
    from geomotif.spatial import CameraPose

    from beatwright.targets.osu.beams import Beam

# The travel clock uses symbolic rings and lines. Texture selection comes after capture.
SOURCES = (
    "beam",
    "coal",
    "disk",
    "dot",
    "east",
    "flare",
    "heaven",
    "mist",
    "qglow",
    "ring",
    "sbar",
    "sbeatwright_repo",
    "smade_with",
    "spire0",
    "spire1",
    *(f"split{i}" for i in range(12)),
    "star",
    "swake",
    "west",
)
_TEXTURES = {s: i for i, s in enumerate(SOURCES)}
_SCENE = 10_000_000
_RECORD = Struct("<II8d")


def ownership(scene: int, feature: int, t: int) -> tuple[int, int]:
    """Carry six rim profiles, eight rings and one light through the pool shot."""
    if scene == 2 and t < 51000:
        if 9020 <= feature < 9026:
            return 3, (1016 if feature < 9022 else 1050) + feature - 9020
        if 8100 <= feature < 8108:
            return 3, 1000 + 2 * (feature - 8100)
        if feature == 8110:
            return 3, 1040
    return scene, feature


def identity(key: int) -> tuple[int, int]:
    """Recover the scene and feature from a packed visit id."""
    return divmod(key, _SCENE)


@cache
def _projector() -> BeamProjector:
    return BeamProjector(
        texture=_TEXTURES["beam"],
        reference_scale=70.0,
        weights=(0.18, 4.5),
        overscan=12.0,
        margin=10.0,
        minimum=(0.8, 1.6),
        overlap=(1.2, 0.56),
        attenuation=0.64,
        opacity_cutoff=0.016,
        max_dimension=5800.0,
    )


class Emit:
    """Place each world line between its original neighbors in film draw order."""

    def __init__(self: Self, t: int) -> None:
        self.t = t
        self.body = bytearray()
        self._pending: list[Beam] = []
        self._camera: CameraPose | None = None
        self._alpha = 1.0
        self._lines = _projector()

    def _flush(self: Self) -> None:
        if self._pending and self._camera is not None:
            self.body.extend(self._lines.project(self._camera, self._pending, gain=self._alpha))
            self._pending.clear()

    def _key(self: Self, scene: int, feature: int) -> int:
        if scene == 2:
            scene, feature = ownership(scene, feature, self.t)
        if not 0 <= feature < _SCENE:
            raise ValueError(f"Invalid feature number {feature} at {self.t} ms")
        return scene * _SCENE + feature

    def line(
        self: Self,
        scene: int,
        feature: int,
        cam: CameraPose,
        a: Point3,
        b: Point3,
        width: float,
        opacity: float,
        alpha: float,
    ) -> None:
        """Defer adjacent lines that share a camera and gain."""
        if cam is not self._camera or self._alpha != alpha:
            self._flush()
            self._camera = cam
            self._alpha = alpha
        self._pending.append((self._key(scene, feature), a, b, width, opacity))

    def __call__(
        self: Self,
        scene: int,
        feature: int,
        stem: str,
        x: float,
        y: float,
        w: float,
        h: float,
        angle: float,
        opacity: float,
        taper: float,
    ) -> None:
        """Place a screen rectangle after any pending lines."""
        self._flush()
        self.body.extend(
            _RECORD.pack(
                self._key(scene, feature),
                _TEXTURES[stem],
                pi if stem == "ring" else tau,
                x,
                y,
                w,
                h,
                angle,
                opacity,
                taper,
            )
        )

    def finish(self: Self) -> bytes:
        """Return the last lines along with the preceding marks."""
        self._flush()
        return bytes(self.body)
