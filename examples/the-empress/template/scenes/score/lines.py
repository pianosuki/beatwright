"""One lyric plan per line, including its attachments."""

from __future__ import annotations

from collections.abc import Mapping

from scenes.score.presentation import COLLAPSE, OUTRO
from scenes.score.records import Chase, Group, Line, Outline, Row, Slot, Timing

CHORUS1_ROWS = {
    "L01": (3, 4),
    "L02": (3, 2),
    "L03": (3, 5),
    "L04": (3, 3),
}

CHORUS2_ROWS = {
    "L22": (2, 3),
    "L23": (4, 2, 3),
    "L24": (3, 4),
    "L25": (4, 2),
}

OUTRO_LANES = {"L51": 73, "L52": 184, "L53": 73, "L54": 184}

GHOST_WORDS = {"L01": "free", "L02": "glory", "L03": "blood", "L04": "declare"}


def _chorus1(rows: tuple[int, ...], size: int, ghost: str) -> Line:
    return Line("chorus1", rows=(rows,), size=size, emphasis=1.42, echo_words=(ghost,))


def _chorus2(rows: tuple[int, ...], motion: str, size: int | None = None) -> Line:
    return Line("chorus2", rows=(rows,), motion=motion, size=size)


def _outro(line: str, rows: tuple[int, ...], timing: Timing | None = None) -> Line:
    lane = OUTRO_LANES[line]
    return Line(
        "outro",
        rows=(rows,),
        motion="ashes",
        emphasis=1.04,
        plans={
            0: Group(
                counts=rows,
                rows=(
                    Row(baseline=217 + lane, max_width=550, mode="ash"),
                    Row(baseline=285 - 12.5 + lane, max_width=550, mode="ash"),
                ),
            )
        },
        timing={0: timing} if timing else {},
    )


LINES: Mapping[str, Line] = {
    "L01": _chorus1(CHORUS1_ROWS["L01"], 42, GHOST_WORDS["L01"]),
    "L02": _chorus1(CHORUS1_ROWS["L02"], 42, GHOST_WORDS["L02"]),
    "L03": _chorus1(CHORUS1_ROWS["L03"], 42, GHOST_WORDS["L03"]),
    "L04": _chorus1(CHORUS1_ROWS["L04"], 42, GHOST_WORDS["L04"]),
    "L05": Line("verse", groups=(4, 4), motion="pressure"),
    "L06": Line("verse", groups=(2, 4), motion="pressure"),
    "L07": Line(
        "verse",
        groups=(3,),
        motion="monolith",
        plans={
            0: Group(rows=(Row(anchor=True, baseline=315, center=320, size=33, target_width=545),))
        },
    ),
    "L08": Line("verse", groups=(4, 4), motion="pressure"),
    "L09": Line("verse", groups=(4, 4), motion="pressure"),
    "L10": Line("verse", groups=(3, 3), motion="pressure"),
    "L11": Line("verse", groups=(5,), motion="pressure"),
    "L12": _chorus1(CHORUS1_ROWS["L01"], 45, GHOST_WORDS["L01"]),
    "L13": _chorus1(CHORUS1_ROWS["L02"], 45, GHOST_WORDS["L02"]),
    "L14": _chorus1(CHORUS1_ROWS["L03"], 45, GHOST_WORDS["L03"]),
    "L15": _chorus1(CHORUS1_ROWS["L04"], 45, GHOST_WORDS["L04"]),
    "L16": Line(
        "verse",
        groups=(5, 2, 3),
        motion="severing",
        plans={
            2: Group(
                rows=(
                    Row(words=(0, 1), baseline=260, center=160, target_width=240),
                    Row(words=(1, 2), baseline=174, center=345, size=30),
                    Row(words=(2, None), baseline=360, center=490, target_width=285),
                )
            )
        },
    ),
    "L17": Line(
        "verse",
        groups=(3, 3, 4),
        motion="severing",
        chase=Chase("cut", ((5, -3), (-24, -9), (-31, -11))),
        slots={
            0: Slot(130, -5, "left", 0.05),
            1: Slot(340, 640, "right", 0.04),
            2: Slot(240, 50, "left", -0.065),
        },
        timing={0: Timing(fade_at_group=2)},
    ),
    "L18": Line("verse", groups=(4, 5), motion="severing"),
    "L19": Line(
        "verse",
        groups=(5, 3, 1),
        motion="severing",
        plans={
            2: Group(
                rows=(Row(baseline=272, target_width=540),), motion="collapse", style="stressed"
            )
        },
        outlines={"L19W09": Outline("release")},
    ),
    "L20": Line(
        "stressed",
        groups=(2, 2, 2, 3),
        motion="collapse",
        plans={
            0: Group(rows=(Row(anchor=True, baseline=265, center=205, size=33, target_width=390),)),
            1: Group(rows=(Row(anchor=True, baseline=365, center=420, size=33, target_width=430),)),
            2: Group(
                rows=(
                    Row(words=(0, 1), baseline=255, center=225, target_width=420),
                    Row(words=(1, None), baseline=320, center=330, size=33),
                )
            ),
            3: Group(
                rows=(
                    Row(words=(0, 1), baseline=330, center=385, target_width=420),
                    Row(words=(1, None), baseline=398, center=465, size=33),
                )
            ),
        },
        outlines={
            "L20W02": Outline("down"),
            "L20W04": Outline("tremor"),
            "L20W05": Outline("tremor"),
            "L20W07": Outline("tremor"),
        },
    ),
    "L21": Line(
        "stressed",
        groups=(1, 2, 1),
        motion="collapse",
        plans={
            0: Group(rows=(Row(baseline=195, center=215, target_width=355),)),
            1: Group(rows=(Row(anchor=True, baseline=360, center=430, size=33, target_width=360),)),
            2: Group(rows=(Row(baseline=280, target_width=535),)),
        },
        timing={2: Timing(fade_ms=114199, end_ms=115088)},
        outlines={
            "L21W01": Outline("tremor"),
            "L21W03": Outline("tremor"),
            "L21W04": Outline("tremor", tremor=(2, 3)),
        },
    ),
    "L22": _chorus2(CHORUS2_ROWS["L22"], "sovereign"),
    "L23": _chorus2(CHORUS2_ROWS["L23"], "sovereign"),
    "L24": _chorus2(CHORUS2_ROWS["L24"], "sovereign"),
    "L25": _chorus2(CHORUS2_ROWS["L25"], "sovereign"),
    "L26": Line(
        "bridge",
        motion="gravity",
        plans={
            0: Group(rows=(Row(anchor=True, baseline=303, center=250, size=33, target_width=345),))
        },
    ),
    "L27": Line(
        "bridge",
        motion="gravity",
        plans={
            0: Group(
                rows=(
                    Row(words=(0, 1), baseline=144, center=235, size=64),
                    Row(words=(1, -1), baseline=200, center=305, size=35),
                    Row(words=(-1, None), baseline=317, center=390, target_width=375),
                )
            )
        },
    ),
    "L28": Line(
        "bridge",
        groups=(2, 4),
        motion="gravity",
        plans={
            0: Group(
                rows=(
                    Row(words=(0, 1), baseline=194, center=320, target_width=475),
                    Row(words=(1, None), baseline=342, center=320, target_width=550),
                ),
                motion="inferno",
            ),
            1: Group(
                rows=(
                    Row(words=(0, -1), baseline=95, center=320, max_width=560, size=48),
                    Row(words=(-1, None), baseline=367, center=320, target_width=570),
                )
            ),
        },
        lights={"L28W05": ("sweep",)},
    ),
    "L29": Line("verse", groups=(4, 3), motion="broken"),
    "L30": Line("verse", groups=(2, 3), motion="broken"),
    "L31": Line(
        "verse",
        groups=(4,),
        motion="monolith",
        plans={
            0: Group(rows=(Row(anchor=True, baseline=315, center=320, size=33, target_width=460),))
        },
    ),
    "L32": Line("verse", groups=(3, 3), motion="broken"),
    "L33": Line("verse", groups=(4, 4), motion="broken"),
    "L34": Line(
        "title",
        motion="monument",
        plans={
            0: Group(
                rows=(
                    Row(words=(0, 1), baseline=99, size=30),
                    Row(words=(1, 2), baseline=218, size=92, mode="hollow", target_width=480),
                    Row(words=(2, None), baseline=366, size=118, target_width=625),
                )
            )
        },
    ),
    "L35": Line(
        "verse",
        groups=(4, 4, 1),
        motion="broken",
        plans={
            2: Group(
                rows=(Row(baseline=238, target_width=370),), motion="overthrow", style="stressed"
            )
        },
        timing={2: Timing(fade_ms=158754, end_ms=159088)},
        outlines={"L35W09": Outline("sky")},
    ),
    "L36": Line(
        "stressed",
        groups=(4,),
        motion="overthrow",
        plans={
            0: Group(
                rows=(
                    Row(words=(0, 2), baseline=318, center=230, max_width=400),
                    Row(words=(2, 3), baseline=90, center=50, size=29),
                    Row(words=(3, None), baseline=205, center=435, target_width=425),
                )
            )
        },
        outlines={
            "L36W01": Outline("tremor"),
            "L36W02": Outline("down"),
            "L36W04": Outline("tremor", layers=(0,)),
        },
        echo={"L36W04": ("crown-outline",)},
    ),
    "L37": Line(
        "stressed",
        groups=(4, 2),
        motion="overthrow",
        plans={
            0: Group(rows=(Row(anchor=True, baseline=275, center=245, size=33, target_width=470),)),
            1: Group(rows=(Row(anchor=True, baseline=365, center=410, size=33, target_width=440),)),
        },
        outlines={
            "L37W02": Outline("tremor"),
            "L37W04": Outline("tremor"),
            "L37W06": Outline("tremor"),
        },
        settle_dy=25.0,
    ),
    "L38": Line(
        "stressed",
        groups=(3,),
        motion="overthrow",
        plans={
            0: Group(rows=(Row(anchor=True, baseline=365, center=320, target_width=570, size=67),))
        },
        outlines={
            "L38W01": Outline("tremor", layers=(), tremor=(0, 1)),
            "L38W02": Outline("tremor", layers=(), tremor=(0, 1)),
            "L38W03": Outline("tremor", tremor=(2, 3)),
        },
    ),
    "L39": Line(
        "stressed",
        groups=(5,),
        motion="overthrow",
        plans={
            0: Group(
                rows=(
                    Row(words=(0, 3), baseline=142, center=270, size=40),
                    Row(words=(3, None), baseline=322, center=350, target_width=570, mode="carved"),
                )
            )
        },
        timing={0: Timing(fade_ms=173977, end_ms=174199)},
        word_motion={"L39W04": "black-verdict", "L39W05": "black-verdict"},
    ),
    "L40": _chorus2(CHORUS2_ROWS["L22"], "reconstructed", 49),
    "L41": _chorus2(CHORUS2_ROWS["L23"], "reconstructed", 49),
    "L42": _chorus2(CHORUS2_ROWS["L24"], "reconstructed", 49),
    "L43": _chorus2(CHORUS2_ROWS["L25"], "reconstructed", 49),
    "L44": Line(
        "bridge",
        motion="gravity",
        plans={
            0: Group(rows=(Row(anchor=True, baseline=303, center=250, size=33, target_width=345),))
        },
    ),
    "L45": Line(
        "bridge",
        motion="gravity",
        plans={
            0: Group(
                rows=(
                    Row(words=(0, 1), baseline=144, center=235, size=64),
                    Row(words=(1, -1), baseline=200, center=305, size=35),
                    Row(words=(-1, None), baseline=317, center=390, target_width=375),
                )
            )
        },
    ),
    "L46": Line(
        "bridge",
        groups=(3, 3),
        motion="gravity",
        plans={
            0: Group(
                rows=(
                    Row(words=(0, 2), baseline=60, center=320, size=48, emphasis=1.0),
                    Row(words=(2, None), baseline=317, center=320, target_width=595),
                ),
                motion="heavens",
            ),
            1: Group(
                rows=(
                    Row(
                        words=(0, 1),
                        baseline=175,
                        center=130,
                        target_width=300,
                        mode="carved",
                        emphasis=1.0,
                        color=COLLAPSE.outline_color,
                        stroke_px=COLLAPSE.outline_px,
                    ),
                    Row(
                        words=(1, 2),
                        baseline=175,
                        center=510,
                        target_width=300,
                        mode="carved",
                        emphasis=1.0,
                        color=COLLAPSE.outline_color,
                        stroke_px=COLLAPSE.outline_px,
                    ),
                    Row(
                        words=(2, None),
                        baseline=389,
                        center=320,
                        target_width=650,
                        mode="carved",
                        emphasis=1.0,
                        color=COLLAPSE.outline_color,
                        stroke_px=COLLAPSE.outline_px,
                    ),
                ),
                motion="cataclysm",
            ),
        },
        timing={1: Timing(collapse=True)},
    ),
    "L47": _chorus1(CHORUS1_ROWS["L01"], 46, GHOST_WORDS["L01"]),
    "L48": _chorus1(CHORUS1_ROWS["L02"], 46, GHOST_WORDS["L02"]),
    "L49": _chorus1(CHORUS1_ROWS["L03"], 46, GHOST_WORDS["L03"]),
    "L50": _chorus1(CHORUS1_ROWS["L04"], 46, GHOST_WORDS["L04"]),
    "L51": _outro("L51", CHORUS1_ROWS["L01"]),
    "L52": _outro("L52", CHORUS1_ROWS["L02"]),
    "L53": _outro("L53", CHORUS1_ROWS["L03"]),
    "L54": _outro(
        "L54",
        CHORUS1_ROWS["L04"],
        Timing(fade_ms=OUTRO.final_phrase_fade_start_ms, end_ms=OUTRO.lyric_end_ms),
    ),
}

# Reviewed per-cue offsets from the lyric clearance pass.
SHIFTS: Mapping[str, tuple[float, float]] = {
    "L05W01": (0, 20),
    "L05W02": (0, 20),
    "L05W03": (0, 20),
    "L05W04": (0, 20),
    "L09W01_a": (0, 20),
    "L09W01_b": (0, 20),
    "L09W02": (0, 20),
    "L09W03": (0, 20),
    "L11W01": (0, 20),
    "L11W02": (0, 20),
    "L11W03": (0, 20),
    "L11W04": (0, 20),
    "L11W05": (0, 20),
    "L46W01": (20, 36),
    "L46W02": (20, 36),
    "L21W02": (20, 0),
}

# Use the gold shimmer for these words. The usual light is the violet bloom.
GOLD_WORDS = frozenset({"wrath", "end", "blade"})
LIGHT_WORDS_SWEEP = frozenset({"sharpen", "senses", "wrath", "god", "wake", "sleep", "end"})
LIGHT_WORDS_SHAFT = frozenset({"sharpen", "wrath", "wake", "end"})
RADIANCE_WORDS = ("sharpen", "wrath", "wake", "end")
