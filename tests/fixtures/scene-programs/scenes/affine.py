"""Centered PNG geometry, a pivot and real parent-induced shear.

Import ../assets/affine-tile.png as affine_tile before selecting this example.
make_scene(..., shear=False) is the supported axis-aligned osu! variant.
"""

from beatwright.author import (
    BuildContext,
    Canvas,
    Clip,
    Group,
    Image,
    Rect,
    Scene,
    Transform,
    at_ms,
    curve,
    deg,
    lms,
    ms,
    tween,
)


def make_scene(asset: str, *, canvas: Canvas | None = None, shear: bool = True) -> Scene:
    """Center a PNG and apply an optional parent shear."""
    treatment = Clip(
        duration=ms(1000),
        nodes=(
            Group(
                id="rig",
                during=(lms(0), lms(1000)),
                transform=Transform(position=(480, 270), scale=(1.5, 0.75)),
                opacity=curve(0, (tween(lms(0), lms(1000), 0, 1),)),
                nodes=(
                    Rect(
                        id="panel",
                        during=(lms(0), lms(1000)),
                        width=160,
                        height=100,
                        fill="#ffffff",
                        opacity=0.15,
                    ),
                    Image(
                        id="tile",
                        during=(lms(0), lms(1000)),
                        width=96,
                        height=48,
                        asset=asset,
                        transform=Transform(
                            position=(20, 0), pivot=(12, -6), rotation=deg(30 if shear else 0)
                        ),
                        opacity=0.8,
                        order=1,
                    ),
                ),
            ),
        ),
    )
    return Scene(
        id="affine_study",
        name="Affine image study",
        canvas=canvas or Canvas(960, 540),
        items=(
            treatment.place(id="first", at=at_ms(0)),
            treatment.place(id="second", at=at_ms(1500)),
        ),
    )


def build(ctx: BuildContext) -> Scene:
    """Build the PNG geometry fixture."""
    return make_scene(ctx.asset("affine_tile"), canvas=ctx.canvas)
