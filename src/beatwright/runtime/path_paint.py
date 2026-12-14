"""Send a captured connected-path sample to the installed Rust painter."""

from __future__ import annotations

from concurrent.futures import CancelledError
from typing import Literal, Self, cast

from beatwright.model.path_exposure import Panorama, PathExposure
from beatwright.runtime.engine import CancellationToken, native_module

type Triple = tuple[float, float, float]
type Highlight = tuple[Triple, float, float, Triple | None]
type Effects = tuple[tuple[int, float] | None, Triple | None, Highlight | None, bool]
type Texture = tuple[int, int, bytes]
type Levels = tuple[int, int, tuple[float, float] | None, int]


class PathCancellation:
    """Signal a capture or an active paint call from another thread."""

    def __init__(self: Self) -> None:
        self._token: CancellationToken = native_module().CancellationToken()

    def cancel(self: Self) -> None:
        """Cancel all calls that share this one-way signal."""
        self._token.cancel()

    def check(self: Self) -> None:
        """Raise CancelledError after cancellation."""
        if self._token.is_cancelled():
            raise CancelledError("Path capture cancelled")


def paint_paths(
    packet: bytes,
    canvas: tuple[int, int],
    width: int,
    work: int,
    cancel: PathCancellation | None,
    panorama: Texture | None = None,
    exposure: Levels | None = None,
    effects: Effects | None = None,
    *,
    rgb: bool = False,
) -> bytes:
    """Paint one complete sample, propagating cancellation without partial pixels."""
    engine = native_module()
    if not hasattr(engine, "_paint_paths"):
        raise ValueError("Update beatwright-engine to render connected paths")
    try:
        token = None if cancel is None else cancel._token
        if effects is not None:
            try:
                result = engine._paint_paths(
                    packet,
                    canvas,
                    width,
                    work,
                    token,
                    panorama,
                    exposure,
                    effects,
                    *((True,) if rgb else ()),
                )
            except TypeError as error:
                raise ValueError(
                    "Update beatwright-engine for path effects and video output"
                ) from error
        elif panorama is None and exposure is None:
            result = engine._paint_paths(packet, canvas, width, work, token)
        else:
            try:
                result = engine._paint_paths(packet, canvas, width, work, token, panorama, exposure)
            except TypeError as error:
                raise ValueError(
                    "Update beatwright-engine for panorama and exposure support"
                ) from error
    except engine.CancelledError as error:
        raise CancelledError("Path render cancelled") from error
    return cast(bytes, result)


def paint_sample(
    packet: bytes,
    canvas: tuple[int, int],
    width: int,
    work: int,
    cancel: PathCancellation | None,
    texture: Panorama | None,
    exposure: PathExposure | None,
    format: Literal["gray8", "yuv420p", "rgb24"],
) -> bytes:
    """Use the same output transform for live clips and compiled samples."""
    fade = exposure.fade if exposure else None
    glow = exposure.cross_glow if exposure else None
    tint = exposure.tint if exposure else None
    video = format != "gray8"
    return paint_paths(
        packet,
        canvas,
        width,
        work,
        cancel,
        None if texture is None else (texture.width, texture.height, texture.pixels),
        None
        if exposure is None
        else (exposure.dark, exposure.light, exposure.wipe, exposure.block),
        None
        if not video and fade is None and glow is None and tint is None
        else (
            fade,
            glow,
            None if tint is None else (tint.yuv, tint.opacity, tint.gain, tint.ring),
            video,
        ),
        rgb=format == "rgb24",
    )
