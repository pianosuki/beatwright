"""One motion parameter record per reviewed physical."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from scenes.score.records import Motion

LAYER_OFFSETS: Mapping[str, tuple[float, float]] = {
    "silhouette": (-11, 8),
    "ghost": (7, -5),
    "fire-red": (-3, -4),
    "fire-orange": (3, -8),
    "fire-gold": (0, -12),
}

_CHORUS1 = Motion(
    "chorus1",
    entry_scale_gain=0.055,
    front=1.1,
    rear=3.2,
    rear_offset=(7, 5),
    ghost_scale=0.8,
    reprise=(1.0, 1.35, 0.65, 0.65),
)

MOTION: Mapping[str, Motion] = {
    "monument": Motion("fire", entry_scale=1.02, scale_words={"empress": 1.045}),
    "inferno": Motion(
        "fire", entry_scale=1.02, rise=-25.0, echo=("fire-red", "fire-orange", "fire-gold")
    ),
    "cataclysm": Motion(
        "fire",
        entry_scale=1.02,
        scale_words={"down": 1.045},
        fall_words=("down",),
        echo=("silhouette", "ghost"),
        collapse_outline=True,
    ),
    "black-verdict": Motion(
        "fire", entry_scale=1.02, tighten=(173310, 111, 0.65), echo=("silhouette", "ghost")
    ),
    "ashes": Motion("outro"),
    "crown": Motion("crown", exit_scale=1.035),
    "invocation": replace(_CHORUS1, opening=(1300, 0.075)),
    "opposition": _CHORUS1,
    "blood": _CHORUS1,
    "ceremony": _CHORUS1,
    "sovereign": Motion(
        "chorus2", entry_scale=1.06, exit_scale=1.04, rise=17.0, carved_amplitude=0.85
    ),
    "reconstructed": Motion(
        "chorus2", entry_scale=1.02, exit_scale=1.025, rise=9.0, carved_amplitude=0.85
    ),
    "pressure": Motion(
        "verse",
        entry_scale=1.12,
        travel=24.0,
        entry_y=19.2,
        rotation_in=0.035,
        rotation_out=0.016,
        drift=6.0,
        drift_rule="center",
        drift_ratio=0.025,
    ),
    "severing": Motion(
        "verse",
        entry_scale=1.12,
        travel=32.0,
        entry_y=25.6,
        rotation_in=0.035,
        rotation_out=0.016,
        drift=6.0,
        drift_rule="signed",
    ),
    "broken": Motion(
        "verse",
        entry_scale=1.12,
        exit_scale=1.025,
        travel=24.0,
        entry_y=19.2,
        rotation_in=0.035,
        rotation_out=0.016,
        drift=6.0,
        drift_rule="signed",
        drift_scale=0.6,
    ),
    "monolith": Motion("verse", entry_scale=1.035, travel=6.0, entry_y=3.0),
    "collapse": Motion(
        "stressed",
        entry_scale=1.07,
        exit_scale=1.055,
        inward_words=("myself",),
        rise_words=("sky", "crown"),
        hold_words=("released",),
        hold_until_ms=99532,
    ),
    "overthrow": Motion(
        "stressed",
        entry_scale=1.07,
        exit_scale=1.055,
        inward_words=("myself",),
        rise_words=("sky", "crown"),
        hold_words=("released",),
        hold_until_ms=99532,
    ),
    "gravity": Motion(
        "bridge",
        entry_scale=1.025,
        entry_y=-12.0,
        drift_ratio=0.04,
        blade_words=("blade",),
    ),
    "heavens": Motion("bridge", entry_scale=1.025, entry_y=-12.0, drift_ratio=0.04),
}
