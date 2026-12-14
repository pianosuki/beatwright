"""Layout families choose an occurrence slot and its rows."""

from __future__ import annotations

from collections.abc import Mapping

from scenes.score.presentation import LIGHTING
from scenes.score.records import Family, Row, Slot

VERSE_SLOTS: Mapping[str, tuple[Slot, ...]] = {
    "pressure": (
        Slot(137, -35, "left", -0.045),
        Slot(337, 665, "right", 0.04),
        Slot(265, 75, "left", -0.02),
        Slot(190, 650, "right", 0.045),
    ),
    "severing": (
        Slot(154, -20, "left", -0.065),
        Slot(340, 650, "right", -0.065),
        Slot(250, 10, "left", 0.05),
        Slot(395, 650, "right", 0.04),
    ),
    "broken": (
        Slot(155, 645, "right", 0.06),
        Slot(345, -20, "left", -0.07),
        Slot(244, 655, "right", -0.04),
        Slot(397, -10, "left", 0.07),
    ),
    "monolith": (Slot(315, 320, "center", 0.0),) * 4,
}

CHORUS1_SLOTS: tuple[Slot, ...] = (
    Slot(
        rows=(
            Row(baseline=166, center=295, max_width=570),
            Row(baseline=278, center=345, max_width=660),
        )
    ),
    Slot(
        rows=(
            Row(baseline=135, center=235, max_width=530),
            Row(baseline=345, center=402, max_width=565),
        )
    ),
    Slot(
        rows=(
            Row(baseline=265, center=210, max_width=485),
            Row(baseline=385, center=390, max_width=620),
        )
    ),
    Slot(
        rows=(
            Row(baseline=137, center=335, max_width=605),
            Row(baseline=250, center=335, max_width=635),
        )
    ),
)

CHORUS2_SLOTS: tuple[Slot, ...] = (
    Slot(
        rows=(
            Row(baseline=152, center=290, max_width=580),
            Row(baseline=280, center=355, max_width=655),
        )
    ),
    Slot(
        rows=(
            Row(baseline=130, center=300, max_width=640),
            Row(baseline=228, center=190, max_width=350),
            Row(baseline=340, center=425, max_width=550),
        )
    ),
    Slot(
        rows=(
            Row(baseline=180, center=250, max_width=560),
            Row(baseline=310, center=370, max_width=640),
        )
    ),
    Slot(
        rows=(
            Row(baseline=156, center=320, max_width=650),
            Row(
                baseline=345,
                center=320,
                max_width=585,
                size=88,
                mode="carved",
                color=LIGHTING.end_color,
            ),
        )
    ),
)

BRIDGE_SLOTS: tuple[Slot, ...] = (
    Slot(rows=(Row(anchor=True, baseline=303, center=250, target_width=345),)),
    Slot(
        rows=(
            Row(words=(0, 1), baseline=144, center=235, size=64),
            Row(words=(1, -1), baseline=200, center=305, size=35),
            Row(words=(-1, None), baseline=317, center=390, target_width=375),
        )
    ),
    Slot(
        rows=(
            Row(words=(0, 2), baseline=137, center=250, max_width=500),
            Row(words=(2, 5), baseline=189, center=350, max_width=430, size=37),
            Row(words=(5, None), baseline=408, center=355, target_width=570),
        )
    ),
)

FAMILIES: Mapping[str, Family] = {
    "verse": Family(
        "verse",
        slot_rule="double_ordinal",
        rows_rule="verse",
        slots=VERSE_SLOTS,
        stagger={"broken": (7, 3)},
    ),
    "chorus1": Family(
        "chorus1",
        slot_rule="occurrence",
        rows_rule="counts",
        slots={"": CHORUS1_SLOTS},
        motion=("invocation", "opposition", "blood", "ceremony"),
    ),
    "chorus2": Family(
        "chorus2",
        slot_rule="occurrence",
        rows_rule="counts",
        slots={"": CHORUS2_SLOTS},
    ),
    "bridge": Family("bridge", slot_rule="thirds", slots={"": BRIDGE_SLOTS}),
    "title": Family("title"),
    "outro": Family("outro"),
    "stressed": Family("stressed"),
}
