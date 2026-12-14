"""Exercise the isolated worker against synthetic feature arrays."""

import importlib.util
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Self

import numpy as np

WORKER = Path(__file__).resolve().parents[1] / "worker.py"
DIGEST = "b" * 64


class WorkerTests(unittest.TestCase):
    """Test worker protocol, absolute times, and safe failure messages."""

    def setUp(self: Self) -> None:
        """Set up a private model root and feature directory for each test."""
        temp = tempfile.TemporaryDirectory(dir=WORKER.parent / "tests")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = self.root / "features"
        self.cache.mkdir()
        self.audio = self.root / "recording.wav"
        self.audio.touch()

    def _logits(
        self: Self, language: str, vocab: dict[str, int], frames: int, events: list[tuple[int, str]]
    ) -> None:
        japanese = language == "ja"
        vocab_path = self.root / ("rom/phoneme_vocab.json" if japanese else "music/vocab.json")
        vocab_path.parent.mkdir()
        vocab_path.write_text(json.dumps(vocab), encoding="utf-8")
        logits = np.full((frames, len(vocab)), -8, dtype=np.float32)
        logits[:, 0] = 4
        for frame, token in events:
            logits[frame, vocab[token]] = 12
        if japanese:
            np.save(self.cache / "rom.npy", logits)
            np.save(self.cache / "mix.npy", logits)
            wave = np.zeros(frames * 320, dtype="<f4")
            wave[7680:10240] = 0.25
            fmt = struct.pack("<4sIHHIIHH", b"fmt ", 16, 3, 1, 16000, 64000, 4, 32)
            data = struct.pack("<4sI", b"data", wave.nbytes) + wave.tobytes()
            (self.cache / "voice.wav").write_bytes(
                struct.pack("<4sI4s", b"RIFF", 4 + len(fmt) + len(data), b"WAVE") + fmt + data
            )
        else:
            np.save(self.cache / "bert8.npy", logits)

    def _run(self: Self, **fields: object) -> subprocess.CompletedProcess[bytes]:
        request = {
            "action": "passage",
            "language": "en",
            "audio": str(self.audio),
            "cache": str(self.cache),
            "audio_sha256": DIGEST,
            **fields,
        }
        return subprocess.run(
            [sys.executable, "-I", WORKER],
            input=json.dumps(request).encode(),
            capture_output=True,
            cwd=self.root,
            env={**os.environ, "PYTHONPATH": str(self.root / "invalid")},
            timeout=10,
            check=False,
        )

    def test_latin_passage_respects_absolute_half_open_bounds(self: Self) -> None:
        """Keep the later occurrence and clip the release at the requested end."""
        vocab = {"<blank>": 0, "|": 1, "g": 2, "o": 3, "ê": 4}
        events = [(2, "g"), (4, "o"), (10, "g"), (13, "o"), (17, "|"), (20, "ê")]
        self._logits("pt-BR", vocab, 50, events)
        run = self._run(language="pt-BR", lines=["Go,", "Ê!"], start_ms=212, end_ms=413)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(
            json.loads(run.stdout),
            {
                "schema_version": 1,
                "alignment": {"language": "pt-BR", "audio_sha256": DIGEST},
                "phrases": [
                    [{"text": "Go,", "onset_ms": 212, "release_ms": 412, "flags": []}],
                    [{"text": "Ê!", "onset_ms": 412, "release_ms": 413, "flags": []}],
                ],
            },
        )

    def test_passage_preserves_acoustic_tail_that_whole_song_caps(self: Self) -> None:
        """Apply the different release rules in the two prediction modes."""
        vocab = {"<blank>": 0, "|": 1, "ê": 2}
        self._logits("pt-BR", vocab, 150, [(i, "ê") for i in range(10, 110)])
        passage = self._run(language="pt-BR", lines=["Ê!"], start_ms=150, end_ms=2400)
        predict = self._run(
            action="predict",
            language="pt-BR",
            text="\ufeff[Intro]\nÊ!",
            duration_ms=3000,
            sustains=False,
            recover=True,
        )
        self.assertEqual(passage.returncode, 0, passage.stderr)
        self.assertEqual(predict.returncode, 0, predict.stderr)
        long_cue = json.loads(passage.stdout)["phrases"][0][0]
        short_cue = json.loads(predict.stdout)["phrases"][0][0]
        self.assertEqual((long_cue["onset_ms"], long_cue["release_ms"]), (212, 2212))
        self.assertEqual((short_cue["onset_ms"], short_cue["release_ms"]), (212, 1712))

    @unittest.skipUnless(
        importlib.util.find_spec("sudachipy") and importlib.util.find_spec("sudachidict_small"),
        "requires the Japanese dictionary",
    )
    def test_japanese_passage_uses_the_vocal_slice(self: Self) -> None:
        """Preserve explicit words and extend their releases using local vocal energy."""
        vocab = {"<blank>": 0, "ka": 1, "na": 2, "u": 3, "mi": 4}
        self._logits("ja", vocab, 80, [(7, "ka"), (12, "na"), (17, "u"), (24, "mi")])
        run = self._run(language="ja", lines=["かな うみ"], start_ms=130, end_ms=900)
        self.assertEqual(run.returncode, 0, run.stderr)
        cues = json.loads(run.stdout)["phrases"][0]
        self.assertEqual([cue["text"] for cue in cues], ["かな", "うみ"])
        self.assertEqual([cue["onset_ms"] for cue in cues], [152, 352])
        self.assertEqual([cue["release_ms"] for cue in cues], [352, 660])

    def test_rejects_nonfinite_logits_and_keeps_private_text_out_of_errors(self: Self) -> None:
        """Return actionable errors on stdout without disclosing request text."""
        vocab = {"<blank>": 0, "|": 1, "g": 2, "o": 3}
        self._logits("en", vocab, 30, [(2, "g"), (5, "o")])
        secret = "private-unsupported-lyrics"
        run = self._run(lines=[secret], start_ms=0, end_ms=300)
        self.assertEqual(run.returncode, 1)
        self.assertIn("Unsupported sung cue", json.loads(run.stdout)["error"])
        self.assertNotIn(secret.encode(), run.stdout + run.stderr)
        logits = np.load(self.cache / "bert8.npy")
        logits[8, 0] = np.nan
        np.save(self.cache / "bert8.npy", logits)
        run = self._run(lines=["Go"], start_ms=0, end_ms=300)
        self.assertEqual(run.returncode, 1)
        self.assertIn("nonfinite cached logits", json.loads(run.stdout)["error"])

    def test_rejects_invalid_bounds_and_nonempty_feature_output(self: Self) -> None:
        """Reject invalid requests before starting acoustic inference."""
        invalid = self._run(lines=["Go"], start_ms=True, end_ms=100)
        self.assertEqual(invalid.returncode, 1)
        self.assertIn("integer", json.loads(invalid.stdout)["error"])
        (self.cache / "existing").touch()
        nonempty = self._run(action="features")
        self.assertEqual(nonempty.returncode, 1)
        self.assertIn("empty", json.loads(nonempty.stdout)["error"])

    def test_english_sustains_reuse_cached_vocals(self: Self) -> None:
        """No separator or original audio is available when rechecking words."""
        vocab = {"<blank>": 0, "|": 1, "a": 2}
        self._logits("en", vocab, 150, [(i, "a") for i in range(10, 110)])
        self._logits("ja", {"<blank>": 0}, 150, [])
        result = self._run(
            action="predict", text="A", duration_ms=3000, sustains=True, recover=False
        )
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(json.loads(result.stdout)["phrases"][0][0]["text"], "A")
