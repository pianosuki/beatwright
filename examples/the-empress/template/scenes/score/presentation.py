"""Values for the reviewed styles, palette, lighting and chains."""

from __future__ import annotations

from collections.abc import Mapping

from scenes.score.records import (
    Artwork,
    ChainLane,
    ChainPassage,
    Chains,
    Collapse,
    EntryFlash,
    Lighting,
    Outro,
    StressedOutlines,
    Style,
    V73Outlines,
)

# Font file, relative to the project's font roots, to the project font ID.
FONTS: Mapping[str, str] = {
    "metalmania/MetalMania-Regular.ttf": "metalmania",
    "cinzeldecorative/CinzelDecorative-Bold.ttf": "cinzel-bold",
    "cinzeldecorative/CinzelDecorative-Black.ttf": "cinzel-black",
}


STYLES: Mapping[str, Style] = {
    "verse": Style(
        "metalmania/MetalMania-Regular.ttf",
        49,
        ((190, 5, 5), (202, 38, 5), (215, 75, 5), (227, 116, 5)),
        2,
        2,
        hold_ticks=2,
    ),
    "stressed": Style(
        "metalmania/MetalMania-Regular.ttf",
        65,
        ((190, 5, 5), (202, 38, 5), (215, 75, 5), (227, 116, 5)),
        4,
        4,
        fade_to_next=True,
    ),
    "chorus1": Style(
        "cinzeldecorative/CinzelDecorative-Bold.ttf",
        42,
        ((190, 5, 5), (202, 38, 5), (153, 49, 216), (216, 49, 199)),
        2,
        4,
        echo=("silhouette",),
    ),
    "chorus2": Style(
        "cinzeldecorative/CinzelDecorative-Black.ttf",
        46,
        ((153, 49, 216), (216, 49, 199), (227, 116, 5), (240, 162, 5)),
        4,
        4,
    ),
    "bridge": Style(
        "metalmania/MetalMania-Regular.ttf",
        51,
        ((190, 5, 5), (215, 75, 5), (227, 116, 5)),
        4,
        4,
    ),
    "title": Style(
        "cinzeldecorative/CinzelDecorative-Black.ttf",
        108,
        ((190, 5, 5), (227, 116, 5), (153, 49, 216)),
        2,
        4,
        echo=("silhouette", "ghost"),
    ),
    "outro": Style(
        "cinzeldecorative/CinzelDecorative-Bold.ttf",
        33,
        ((181, 177, 185), (170, 167, 175)),
        2,
        4,
    ),
}

# Words set one emphasis step larger than their row.
EMPHASIS: frozenset[str] = frozenset(
    {
        "free",
        "deepest",
        "nightmare",
        "glory",
        "despair",
        "blood",
        "end",
        "declare",
        "wings",
        "fool",
        "scars",
        "prison",
        "immortal",
        "blind",
        "weakness",
        "disease",
        "deeds",
        "insane",
        "destroys",
        "everything",
        "gone",
        "fatal",
        "strike",
        "life",
        "death",
        "strings",
        "cut",
        "absolution",
        "snake",
        "heaven",
        "fallen",
        "vampire",
        "released",
        "weed",
        "kill",
        "myself",
        "sharpen",
        "wrath",
        "god",
        "wake",
        "sleep",
        "pain",
        "dismay",
        "flames",
        "blade",
        "outcast",
        "hell",
        "eternal",
        "void",
        "hope",
        "disconnection",
        "sky",
        "tear",
        "crown",
        "drown",
        "spilled",
        "sake",
        "heavens",
        "fall",
    }
)

NORMAL_OPACITY = 0.96
BACKGROUND_OPACITY = 0.22
TREMOR_INTERVAL: tuple[int, int] = (55, 85)

ECHO_ALPHA: Mapping[str, float] = {
    "silhouette": 0.86,
    "ghost": 0.42,
    "fire-red": 0.38,
    "fire-orange": 0.30,
    "fire-gold": 0.22,
    "crown-outline": 0.45,
}

ECHO_COLOR: Mapping[str, tuple[int, int, int]] = {
    "ghost": (153, 49, 216),
    "fire-red": (230, 28, 5),
    "fire-orange": (255, 110, 8),
    "fire-gold": (255, 205, 48),
}


OUTRO = Outro(
    start_ms=259532,
    last_attack_ms=272421,
    last_arrival_opacity=0.36,
    envelope=((259532, 0.72), (266643, 0.52), (272421, 0.36)),
    final_fade_power=1.7,
    final_phrase_fade_start_ms=273754,
    lyric_end_ms=274421,
    end_ms=275532,
)


LIGHTING = Lighting(
    bloom_opacity=0.48,
    shaft_opacity=0.25,
    sweep_ms=666,
    end_color=(220, 18, 28),
    end_shimmer_color=(235, 26, 34),
    tight_outline_opacity=0.25,
)


COLLAPSE = Collapse(
    drift_start_ms=244421,
    exit_start_ms=244977,
    end_ms=245199,
    drift_px=20,
    outline_color=(240, 162, 5),
    outline_px=2,
)


STRESSED_OUTLINES = StressedOutlines(
    words=frozenset(
        {
            "released",
            "down",
            "weed",
            "living",
            "sight",
            "before",
            "kill",
            "myself",
            "sky",
            "tear",
            "crown",
            "drown",
            "blood",
            "spilled",
            "sake",
        }
    ),
    release_start_ms=99532,
    expansion=(1.18, 1.30),
    vertical_travel_px=(30, 52),
    sky_scale=(0.80, 0.64),
)


V73 = V73Outlines(
    colors=((227, 116, 5), (215, 75, 5)),
    opacities=(0.43, 0.29, 0.34, 0.23),
    amplitude_px=(2.2, 2.2, 2.8, 2.8),
    interval_ms=70,
    offsets=((-3, 2), (3, -2), (-5, -3), (5, 3)),
)


ARTWORK = Artwork(
    ending_start_ms=271532,
    ending_peak_ms=273754,
    ending_fade_start_ms=275088,
    ending_context_opacity=0.5,
    ending_expression_opacity=1.0,
)


ENTRY_FLASH = EntryFlash(
    ramp_ms=22,
    near_ms=360,
    near_alpha=0.42,
    far_ms=520,
    far_alpha=0.25,
)


CHAINS = Chains(
    segments_per_chain=4,
    first_tail_segments=0,
    native_size=(128, 269),
    scale=0.62,
    overlap_native_px=2,
    opacity=0.90,
    lanes=(
        ChainLane("front-left", "chain-link-red.png", 25, -15, 1, "front"),
        ChainLane("front-right", "chain-link-red.png", 615, 18, 1, "front"),
        ChainLane("rear-left", "chain-link-purple.png", 130, 12, -1, "middle"),
        ChainLane("rear-right", "chain-link-purple.png", 520, -10, -1, "middle"),
    ),
    passages=(
        ChainPassage(
            "first",
            17310,
            17643,
            17754,
            28421,
            29310,
            540,
            70,
            0.82,
            dim_start=27532,
            dim_end=0.40,
            red_dim_start=26643,
            red_dim_end_time=28421,
        ),
        ChainPassage(
            "immortal",
            56865,
            57198,
            57309,
            71088,
            71977,
            540,
            70,
            0.38,
            spotlight_dim=0.16,
            spotlights=((60280, 60665, 61820, 61985),),
        ),
        ChainPassage("released", 85310, 85643, 85754, 99532, 100421, 540, 90, 0.38),
        ChainPassage(
            "sky",
            143976,
            144309,
            144420,
            158199,
            159088,
            540,
            90,
            0.38,
            spotlight_dim=0.16,
            spotlights=((147400, 147785, 148940, 149105), (152735, 153120, 154935, 155100)),
        ),
    ),
)
