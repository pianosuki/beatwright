"""Explicit silent callout study. Import `japanese` font and `accent` PNG first."""

from beatwright.author import (
    BuildContext,
    Canvas,
    CanvasRect,
    Clip,
    Group,
    Image,
    Isolation,
    Rect,
    Scene,
    Text,
    Transform,
    at_ms,
    curve,
    lms,
    ms,
    srgb,
    step,
    tween,
)


def make_scene(
    font: str, image: str, *, canvas: Canvas | None = None, portable: bool = False
) -> Scene:
    """The portable variant deliberately omits tint, isolation and ink animation."""
    during = (lms(0), lms(1000))
    panels = (
        Rect(
            "red",
            during,
            240,
            130,
            "#dc3c3c" if portable else srgb("#dc3c3c"),
            transform=Transform(position=(390, 280)),
        ),
        Rect(
            "blue",
            during,
            210,
            110,
            "#307fe0" if portable else srgb("#307fe0", alpha=0.75),
            transform=Transform(position=(470, 295)),
        ),
    )
    wording = Text(
        "lyric",
        during,
        text="j言葉g、海。",
        font=font,
        font_size=48,
        language="ja",
        transform=Transform(position=(295, 250)),
        ink=None if portable else curve(srgb("#ffffff"), (step(lms(500), srgb("#ffe078")),)),
    )
    # Animated siblings after text share its clip clock without being restarted.
    underline = Rect(
        "underline",
        during,
        280,
        5,
        "#ffffff"
        if portable
        else curve(srgb("#ffffff"), (tween(lms(0), lms(1000), srgb("#ffffff"), srgb("#40f0c0")),)),
        transform=Transform(position=(435, 270)),
    )
    accent = Image(
        "accent",
        during,
        52,
        52,
        image,
        transform=Transform(position=(555, 320)),
        tint=None if portable else srgb("#ffb040"),
    )
    group = Group(
        "callout",
        during,
        (*panels, wording, underline, accent),
        tint=None
        if portable
        else curve(srgb("#ffffff"), (tween(lms(0), lms(1000), srgb("#ffffff"), srgb("#c0e0ff")),)),
        isolation=None
        if portable
        else Isolation(
            CanvasRect(200, 150, 500, 250), curve(0.4, (tween(lms(0), lms(1000), 0.4, 0.8),))
        ),
    )
    clip = Clip(ms(1000), (group,))
    return Scene(
        "callout",
        canvas or Canvas(960, 540),
        (clip.place(id="first", at=at_ms(0)), clip.place(id="second", at=at_ms(1500))),
        compositing_profile=None if portable else "encoded_srgb_source_over_v1",
    )


def build(ctx: BuildContext) -> Scene:
    """Build the composition fixture with project assets."""
    return make_scene(ctx.font("japanese"), ctx.asset("accent"), canvas=ctx.canvas)
