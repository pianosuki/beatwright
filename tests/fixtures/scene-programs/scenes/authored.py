"""Concise immutable author facade over the shared exact scene engine."""

from beatwright.author import (
    BuildContext,
    Canvas,
    Ease,
    Rect,
    Scene,
    Transform,
    at_ms,
    curve,
    tween,
)


def make_scene(ease: Ease = Ease.LINEAR, canvas: Canvas | None = None) -> Scene:
    """Move and fade a rectangle through an exact time window."""
    window = (at_ms(0), at_ms(2000))
    return Scene(
        id="authored_rect",
        name="Authored moving rectangle",
        canvas=canvas or Canvas(960, 540),
        items=(
            Rect(
                id="moving_rect",
                during=window,
                width=108,
                height=54,
                fill="#2c84d8",
                transform=Transform(
                    position=curve(
                        default=(180, 270),
                        segments=(
                            tween(
                                at_ms(0),
                                at_ms(2000),
                                (180, 270),
                                (780, 270),
                                ease=ease,
                            ),
                        ),
                    )
                ),
                opacity=curve(
                    default=0,
                    segments=(tween(at_ms(0), at_ms(2000), 0, 1),),
                ),
            ),
        ),
    )


def build(ctx: BuildContext) -> Scene:
    """Build the authored motion fixture."""
    return make_scene(canvas=ctx.canvas)
