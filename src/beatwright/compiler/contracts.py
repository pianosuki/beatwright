"""The authoring contract the compiler accepts."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol, Self

if TYPE_CHECKING:
    from beatwright.model.authoring import Canvas, SceneNode
    from beatwright.model.geometry import PathGeometry
    from beatwright.model.scene import ImageAsset
    from beatwright.model.text import PreparedText, TextRasterTarget, TextRequest
    from beatwright.render.reference_text import PreparedReferenceText, ReferenceTextRequest
    from beatwright.render.scene import DrawScene


class LowerableScene(Protocol):
    """Scene fields required for lowering."""

    @property
    def id(self: Self) -> str:
        """Return the stable scene identity."""
        ...

    @property
    def name(self: Self) -> str | None:
        """Return the optional display name."""
        ...

    @property
    def canvas(self: Self) -> Canvas:
        """Return the logical canvas the scene draws on."""
        ...

    @property
    def compositing_profile(self: Self) -> str | None:
        """Return the declared composition profile, if any."""
        ...

    @property
    def items(self: Self) -> tuple[SceneNode, ...]:
        """Return the ordered visual nodes the scene lowers."""
        ...


class AuthoredScene(Protocol):
    """Scene fields and lowering method required by the compiler."""

    @property
    def id(self: Self) -> str:
        """Return the stable scene identity."""
        ...

    @property
    def name(self: Self) -> str | None:
        """Return the optional display name."""
        ...

    @property
    def canvas(self: Self) -> Canvas:
        """Return the logical canvas the scene draws on."""
        ...

    @property
    def compositing_profile(self: Self) -> str | None:
        """Return the declared composition profile, if any."""
        ...

    @property
    def items(self: Self) -> tuple[SceneNode, ...]:
        """Return the ordered visual nodes the scene lowers."""
        ...

    def lower(
        self: Self,
        *,
        asset_resolver: Callable[[str], ImageAsset] | None = None,
        text_resolver: Callable[[TextRequest], PreparedText] | None = None,
        raster_target: TextRasterTarget | None = None,
        reference_resolver: Callable[[ReferenceTextRequest], PreparedReferenceText] | None = None,
        path_resolver: Callable[[PathGeometry], str] | None = None,
    ) -> DrawScene:
        """Compile the scene against the supplied resolvers."""
        ...


def lower_scene(
    scene: LowerableScene,
    *,
    asset_resolver: Callable[[str], ImageAsset] | None = None,
    text_resolver: Callable[[TextRequest], PreparedText] | None = None,
    raster_target: TextRasterTarget | None = None,
    reference_resolver: Callable[[ReferenceTextRequest], PreparedReferenceText] | None = None,
    path_resolver: Callable[[PathGeometry], str] | None = None,
    native_text_dims: bool = False,
) -> DrawScene:
    """Lower the scene using the supplied resolvers."""
    from beatwright.compiler.lower import _AffineLowering, _Lowering, _needs_affine

    if scene.compositing_profile is not None or _needs_affine(scene.items):
        return _AffineLowering(
            scene,
            asset_resolver,
            text_resolver,
            raster_target,
            reference_resolver,
            path_resolver,
            native_text_dims,
        ).build()
    if native_text_dims:
        raise ValueError("Native text dimensions require the affine lowering")
    return _Lowering(scene).build()
