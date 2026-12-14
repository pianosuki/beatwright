"""A timeline with one image that fades in and out."""

from __future__ import annotations

from beatwright.author import BuildContext, Image, Timeline, Transform, at_ms, curve, tween


def build_timeline(ctx: BuildContext) -> Timeline:
    """Fade in over half a second, hold for a second, then fade out."""
    start, end = at_ms(0), at_ms(2000)
    square = Image(
        "compiled",
        (start, end),
        width=144,
        height=144,
        asset=ctx.asset("square"),
        transform=Transform(position=ctx.canvas.center),
        opacity=curve(0, (tween(start, at_ms(500), 0, 1), tween(at_ms(1500), end, 1, 0))),
    )
    return Timeline(ctx.canvas, (square,))
