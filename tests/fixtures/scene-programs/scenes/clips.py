"""One immutable treatment, two placements, independent object lifetimes."""

from beatwright.author import (
    BuildContext,
    Canvas,
    Clip,
    Ease,
    Rect,
    Scene,
    Transform,
    at_ms,
    curve,
    lms,
    ms,
    tween,
)


def make_scene(ease: Ease = Ease.LINEAR, canvas: Canvas | None = None) -> Scene:
    """Place the same clip twice with separate positions and lifetimes."""
    treatment = Clip(
        duration=ms(1000),
        nodes=(
            Rect(
                id="moving",
                during=(lms(0), lms(1000)),
                width=108,
                height=54,
                fill="#2c84d8",
                transform=Transform(
                    position=curve(
                        default=(180, 270),
                        segments=(tween(lms(0), lms(1000), (180, 270), (780, 270), ease=ease),),
                    ),
                ),
                opacity=curve(default=0, segments=(tween(lms(0), lms(1000), 0, 1),)),
            ),
            Rect(
                id="accent",
                during=(lms(250), lms(750)),
                width=50,
                height=30,
                fill="#ff0000",
                transform=Transform(position=(480, 270)),
                opacity=0.5,
                order=1,
            ),
        ),
    )
    return Scene(
        id="clip_study",
        name="Reusable clip study",
        canvas=canvas or Canvas(960, 540),
        items=(
            treatment.place(id="first", at=at_ms(0)),
            treatment.place(id="second", at=at_ms(1500), order=1),
        ),
    )


def build(ctx: BuildContext) -> Scene:
    """Build the clip placement fixture."""
    return make_scene(canvas=ctx.canvas)
