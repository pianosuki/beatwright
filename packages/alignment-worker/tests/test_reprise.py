"""Exercise repeat inference without a recording or model weights."""

import unittest
from typing import Self

import numpy as np
from records import Cue
from reprise import detect


class RepriseTest(unittest.TestCase):
    """Exercise repeat inference with matched and unmatched passages."""

    def setUp(self: Self) -> None:
        """Create a synthetic repeat with a partially transcribed ending."""
        self.vocab = {ch: i for i, ch in enumerate(" abcdefghijklmnopqrstuvwxyz")}
        rng = np.random.default_rng(5)
        p = rng.normal(size=(2400, 27)).astype("f")
        p[:, 0] = 5
        p[1400:2200] = p[100:900]
        self.features = p
        self.cues: list[Cue] = []
        # A B C D occurs twice, with just C D written the second time.
        for i, (name, frame) in enumerate(
            zip("ABCDXYCDZ", [110, 310, 510, 710, 910, 1150, 1810, 2010, 2210], strict=True)
        ):
            for j in range(2):
                self.cues.append(
                    {
                        "text": name + str(j),
                        "line": i,
                        "onset_ms": frame * 20 + j * 1100,
                        "release_ms": frame * 20 + (j + 1) * 1100,
                        "spread_ms": 1800 if name == "Y" else 25,
                    }
                )

    def test_detects_missing_opening_with_confirmed_ending(self: Self) -> None:
        """Recover missing lines when the written ending matches."""
        hit = detect(self.cues, self.features, self.vocab)
        assert hit is not None
        self.assertEqual(
            (hit["before"], hit["first"], hit["count"], hit["delay_ms"]), (6, 0, 2, 26000)
        )

    def test_no_inference_if_searches_agree(self: Self) -> None:
        """Leave a draft with agreeing searches alone."""
        for cue in self.cues:
            cue["spread_ms"] = 10
        self.assertIsNone(detect(self.cues, self.features, self.vocab))

    def test_no_inference_without_repeated_ending(self: Self) -> None:
        """Require the repeated passage to have the same ending."""
        self.cues[-3]["text"] = "other"
        self.assertIsNone(detect(self.cues, self.features, self.vocab))

    def test_wont_duplicate_an_existing_section(self: Self) -> None:
        """Avoid inserting words already written in the second take."""
        for cue in self.cues[8:12]:
            cue["text"] = self.cues[(cue["line"] - 4) * 2 + int(cue["text"][-1])]["text"]
        self.assertIsNone(detect(self.cues, self.features, self.vocab))

    def test_no_inference_from_text_alone(self: Self) -> None:
        """Require acoustic evidence for repeating text."""
        self.features[1400:2200] = 0
        self.assertIsNone(detect(self.cues, self.features, self.vocab))


if __name__ == "__main__":
    unittest.main()
