"""Check the inputs and measured outputs of a local camera rehearsal."""

from __future__ import annotations

import hashlib
import importlib
import math
import wave
from array import array
from pathlib import Path
from types import ModuleType
from zipfile import ZipFile

import pytest


@pytest.fixture
def examples(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    return importlib.import_module("check_examples")


def test_candidate_must_be_unique_and_match_name_and_digest(
    examples: ModuleType, tmp_path: Path
) -> None:
    archive = tmp_path / "source-1.zip"
    archive.write_bytes(b"candidate")
    checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
    receipt = tmp_path / "source-1.zip.sha256"
    receipt.write_text(f"{checksum}  different.zip\n")
    with pytest.raises(ValueError, match="filename"):
        examples.artifact(tmp_path, "source-*.zip")
    receipt.write_text(f"{checksum}  source-1.zip\n")
    assert examples.artifact(tmp_path, "source-*.zip") == archive
    archive.write_bytes(b"changed")
    with pytest.raises(ValueError, match="Checksum"):
        examples.artifact(tmp_path, "source-*.zip")
    (tmp_path / "source-2.zip").touch()
    with pytest.raises(ValueError, match="found 2"):
        examples.artifact(tmp_path, "source-*.zip")


def test_camera_displacement_tracks_identity(examples: ModuleType) -> None:
    initial = {str(i): (float(i), 0.0) for i in range(628)}
    after = dict(reversed(initial.items()))
    after["62"] = (65.0, 4.0)
    assert examples.shift(initial, after) == 5
    after["62"] = (math.inf, 0.0)
    with pytest.raises(ValueError, match="nonfinite"):
        examples.shift(initial, after)
    del after["62"]
    with pytest.raises(ValueError, match="sprite IDs"):
        examples.shift(initial, after)


def test_audio_evidence_rejects_a_different_beat_or_silence(
    examples: ModuleType, tmp_path: Path
) -> None:
    audio = tmp_path / "score.wav"
    a = (array("h", [120, 120, -120, -120]) * 11025).tobytes()
    b = (array("h", [240, 240, 240, 240, -240, -240, -240, -240]) * 5513).tobytes()
    with wave.open(str(audio), "wb") as stream:
        stream.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        stream.writeframes(5 * a + b)
    assert examples.score_match(audio, b) == pytest.approx(1.0)
    assert examples.score_match(audio, a) < 0.01
    assert examples.score_match(audio, bytes(len(a))) == 0
    with pytest.raises(ValueError, match="Truncated"):
        examples.score_match(audio, b"")


def test_geometry_wheel_must_have_the_right_release_inside_and_out(
    examples: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    version = examples.GEOMOTIF_VERSION
    with pytest.raises(ValueError, match="camera examples require"):
        examples.check_geometry(tmp_path / "geomotif-1.3.2-py3-none-any.whl")
    path = tmp_path / f"geomotif-{version}-py3-none-any.whl"
    metadata = f"geomotif-{version}.dist-info/METADATA"
    with ZipFile(path, "w") as archive:
        archive.writestr("geomotif-1.3.2.dist-info/METADATA", "Version: 1.3.2\n")
    monkeypatch.setattr(examples, "GEOMOTIF_WHEEL_SHA256", examples.digest(path))
    with pytest.raises(ValueError, match="METADATA"):
        examples.check_geometry(path)
    for name, release in (("another", version), ("geomotif", "1.3.2"), ("geomotif", version)):
        with ZipFile(path, "w") as archive:
            archive.writestr(metadata, f"Name: {name}\nVersion: {release}\n")
        monkeypatch.setattr(examples, "GEOMOTIF_WHEEL_SHA256", examples.digest(path))
        if (name, release) == ("geomotif", version):
            examples.check_geometry(path)
            with ZipFile(path, "a") as archive:
                archive.writestr("geomotif/__init__.py", "modified")
            with pytest.raises(ValueError, match="SHA-256"):
                examples.check_geometry(path)
        else:
            with pytest.raises(ValueError, match="metadata disagrees"):
                examples.check_geometry(path)


def test_camera_rehearsal_consumes_only_the_expected_pins(
    examples: ModuleType, tmp_path: Path
) -> None:
    path = tmp_path / "example.zip"
    example = "edge-of-the-world"
    member = f"{example}/requirements.txt"
    for recipe in (None, b"geomotif\n", examples.camera_requirements()):
        with ZipFile(path, "w") as archive:
            if recipe is not None:
                archive.writestr(member, recipe)
        with ZipFile(path) as archive:
            if recipe == examples.camera_requirements():
                assert examples.check_requirements(archive, example) == member
            else:
                with pytest.raises(ValueError, match="camera requirements"):
                    examples.check_requirements(archive, example)


def test_score_edit_requires_local_motion_above_compression_noise(examples: ModuleType) -> None:
    noise = [1.4] * 75
    # Every frame changed by the same amount, so the second note has no distinct response.
    with pytest.raises(ValueError, match="indistinguishable"):
        examples._check_ripple(noise)
    later_note = noise.copy()
    later_note[13:19] = [10.0] * 6
    with pytest.raises(ValueError, match="indistinguishable"):
        examples._check_ripple(later_note)
    edited = noise.copy()
    edited[7:13] = [9.0] * 6
    assert examples._check_ripple(edited) == {"attack_luma_delta": 9.0, "tail_luma_delta": 1.4}
    with pytest.raises(ValueError, match="75 frames"):
        examples._check_ripple(edited[:-1])
