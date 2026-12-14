"""Fast tests that need no recordings, models or reference timing files."""

import unittest
from typing import Self

import numpy as np
from proposal import proposal, reasons, rhythm_flags, structure_checks
from records import Cue
from releases import releases


def _line(number: int, step: int = 250) -> list[Cue]:
    return [
        {
            "line": number,
            "text": word,
            "onset_ms": number * 4000 + i * step,
            "release_ms": number * 4000 + i * step + 100,
            "spread_ms": 0,
        }
        for i, word in enumerate(["one", "two", "three", "four"])
    ]


class ReviewTests(unittest.TestCase):
    """Exercise review flags and releases with synthetic inputs."""

    def test_offbeat_is_flagged_without_moving_the_word(self: Self) -> None:
        """Flag an offbeat word while preserving its timing."""
        times = np.arange(30) * 250
        self.assertEqual(list(rhythm_flags(times)), [])
        times[15] += 100
        cues: list[Cue] = [
            {"line": 0, "onset_ms": int(t), "release_ms": int(t) + 100, "spread_ms": 0, "text": "a"}
            for t in times
        ]
        draft = proposal(cues, 1, "en", "a" * 64)
        output = draft["phrases"][0]
        self.assertEqual([i for i, c in enumerate(output) if c["flags"]], [15])
        self.assertEqual(output[15]["flags"], ["rhythm_deviation"])
        self.assertEqual([c["onset_ms"] for c in output], times.tolist())
        self.assertNotIn("flags", cues[15])

    def test_one_outlying_path_per_line(self: Self) -> None:
        """Coalesce only disagreements from the same search path."""
        cues = _line(0) + _line(1)
        for cue in cues:
            t = cue["onset_ms"]
            cue.update(estimates=[t, t + 10, t + 200], spread_ms=200)
        flags = reasons(cues, "en")
        self.assertEqual(flags, [["phrase_disagreement"], [], [], []] * 2)
        cues[1]["estimates"].reverse()
        flags = reasons(cues, "en")
        self.assertEqual(flags[:4], [["timing_disagreement"]] * 4)

    def test_lyric_order_warning(self: Self) -> None:
        """Identify structural anomalies near the beginning of a line."""
        self.assertEqual(structure_checks(_line(0) + _line(1)), [])
        self.assertEqual(structure_checks(_line(0) + _line(1, 600)), [0])
        cues = _line(0) + _line(1)
        cues[5]["spread_ms"] = 1600
        self.assertEqual(structure_checks(cues), [])
        cues[7]["spread_ms"] = 1700
        self.assertEqual(structure_checks(cues), [4])

    def test_short_dip_does_not_end_a_sustained_sound(self: Self) -> None:
        """Ignore a one-frame dip in vocal energy."""
        wave = np.zeros(32000)
        wave[:16000] = 1
        wave[8000:8320] = 0
        (end,) = releases(wave, [0], [100])
        self.assertLessEqual(abs(end - 1000), 20)

    def test_release_stops_at_next_onset(self: Self) -> None:
        """Keep the release from crossing the next sung cue."""
        wave = np.ones(32000)
        self.assertEqual(releases(wave, [0, 853], [100, 870]), [853, 2000])
        with self.assertRaises(ValueError):
            releases(wave, [0, 853], [853, 870])


if __name__ == "__main__":
    unittest.main()
