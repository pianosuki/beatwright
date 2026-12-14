"""Set a line of text from the project's timed lyric cues."""

from beatwright.author import BuildContext, Scene, Text, Transform


def build(ctx: BuildContext) -> Scene:
    """Show each cue at its captured onset and hide it at release."""
    font = ctx.font("jp")
    position = ctx.canvas.width * 0.26, ctx.canvas.height * 0.58
    titles = tuple(
        Text(
            id=f"lyric-{cue.id}",
            during=(cue.onset, cue.release),
            cue_text_id=cue.id,
            font=font,
            font_size=64,
            language="ja",
            transform=Transform(position=position),
        )
        for phrase in ctx.phrases
        for cue in phrase
    )
    return Scene("timed-lyrics", ctx.canvas, titles)
