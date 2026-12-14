"""A shaped Japanese run repeated in an elapsed clip.

Import an appropriate font as japanese before explicitly selecting this example.
make_scene(..., shear=False) is the axis-aligned direct osu! variant.
"""

from beatwright.author import (
    BuildContext,
    Canvas,
    Clip,
    Group,
    Scene,
    Text,
    Transform,
    at_ms,
    curve,
    deg,
    lms,
    ms,
    tween,
)


def make_scene(font: str, *, canvas: Canvas | None = None, shear: bool = True) -> Scene:
    """Shape Japanese text and repeat it in an elapsed clip."""
    phrase = Clip(
        duration=ms(1000),
        nodes=(
            Group(
                id="rig",
                during=(lms(0), lms(1000)),
                transform=Transform(position=(480, 300), scale=(1.5, 0.75)),
                opacity=curve(0, (tween(lms(0), lms(1000), 0, 1),)),
                nodes=(
                    Text(
                        id="line",
                        during=(lms(0), lms(1000)),
                        text="j夜g、言葉。",
                        font=font,
                        font_size=48,
                        language="ja",
                        transform=Transform(rotation=deg(30 if shear else 0)),
                    ),
                ),
            ),
        ),
    )
    return Scene(
        id="text_study",
        name="Shaped text study",
        canvas=canvas or Canvas(960, 540),
        items=(
            phrase.place(id="first", at=at_ms(0)),
            phrase.place(id="second", at=at_ms(1500)),
        ),
    )


def build(ctx: BuildContext) -> Scene:
    """Build the text fixture with the project font."""
    return make_scene(ctx.font("japanese"), canvas=ctx.canvas)
