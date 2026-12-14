from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from beatwright.targets.osu import stream as sprite_io
from beatwright.targets.osu.labels import read_labels
from beatwright.targets.osu.stream import sprite_stream
from beatwright.targets.osu.visits import FittedVisit, Pose, SpriteFormat, Visit

_SHA256 = "a" * 64


@pytest.fixture
def fit() -> FittedVisit:
    return Visit.from_poses(Pose(t, 60, 40, 15, 15) for t in (10, 30)).fit(
        SpriteFormat(texture=(10, 10))
    )


def test_labels_follow_written_declarations(tmp_path: Path, fit: FittedVisit) -> None:
    prefix = (
        b'\xef\xbb\xbf[Events]\r\n//Sprite,ignored\r\nSprite,Background,Centre,"paper.png",320,240\r\n'
        b" F,0,0,30,1\r\n"
    )
    suffix = b'Animation,Foreground,Centre,"iris.png",320,240,4,16,LoopOnce\n F,0,0,30,1'
    sidecar = tmp_path / "labels.json"
    plain, tagged = tmp_path / "plain.osb", tmp_path / "tagged.osb"
    for path, labels_path in ((plain, None), (tagged, sidecar)):
        with sprite_stream(tmp_path) as stream:
            stream.sprite("last.png", fit, birth=0, layer=1, label="sky / other")
            stream.sprite("tie.png", fit, birth=7, label="city / masonry")
            stream.sprite("tie.png", fit, birth=7, label="basilica / dôme")
            stream.sprite("first.png", fit, birth=3)
            report = stream.write_new(path, prefix=prefix, suffix=suffix, labels_path=labels_path)
        if labels_path is None:
            assert set(tmp_path.iterdir()) == {plain}
    assert tagged.read_bytes() == plain.read_bytes()
    digest = hashlib.sha256(tagged.read_bytes()).hexdigest()
    expected = (None, None, "city / masonry", "basilica / dôme", "sky / other", None)
    assert json.loads(sidecar.read_text(encoding="utf-8")) == {
        "version": 1,
        "storyboard_sha256": digest,
        "labels": list(expected),
    }
    assert read_labels(sidecar, digest, report["sprites"]) == expected


@pytest.mark.parametrize("label", ["", " ", "leading ", " leading", "a\nb", "a\x7fb", "a" * 129, 1])
def test_invalid_sprite_label_leaves_spool_intact(
    tmp_path: Path, fit: FittedVisit, label: str
) -> None:
    with sprite_stream(tmp_path) as stream:
        with pytest.raises(ValueError, match="printable sprite label"):
            stream.sprite("rejected.png", fit, birth=0, label=label)
        stream.sprite("valid.png", fit, birth=0, label="🌍" * 128)
        sidecar = tmp_path / "labels.json"
        report = stream.write_new(tmp_path / "valid.osb", labels_path=sidecar)
    assert read_labels(sidecar, report["sha256"], 1) == ("🌍" * 128,)


def test_sidecar_collision_and_failed_storyboard_link_allow_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fit: FittedVisit
) -> None:
    board = tmp_path / "story.osb"
    sidecar = tmp_path / "labels.json"
    sidecar.write_bytes(b"keep existing labels")
    link = sprite_io.os.link

    def lose_board_race(source: str, destination: Path) -> None:
        if destination == board:
            raise FileExistsError("storyboard name taken")
        link(source, destination)

    with sprite_stream(tmp_path) as stream:
        stream.sprite("second.png", fit, birth=2, label="second")
        stream.sprite("first.png", fit, birth=1, label="first")
        with pytest.raises(FileExistsError):
            stream.write_new(board, labels_path=sidecar)
        assert sidecar.read_bytes() == b"keep existing labels"
        assert not board.exists()
        sidecar.unlink()
        with monkeypatch.context() as patch:
            patch.setattr(sprite_io.os, "link", lose_board_race)
            with pytest.raises(FileExistsError, match="name taken"):
                stream.write_new(board, labels_path=sidecar)
        assert not list(tmp_path.iterdir())
        stream.sprite("third.png", fit, birth=3, label="third")
        report = stream.write_new(board, labels_path=sidecar)
    assert read_labels(sidecar, report["sha256"], 3) == ("first", "second", "third")


@pytest.mark.parametrize(
    "payload",
    [
        '"labels":[null],"version":1}',
        '"labels":[null],"extra":0}',
        '"labels":[]}',
        '"labels":"city / masonry"}',
        '"labels":[false]}',
        '"labels":[" a"]}',
        '"labels":["a\\u0000"]}',
        '"labels":["a\\ud800"]}',
    ],
)
def test_read_labels_rejects_invalid_schema(tmp_path: Path, payload: str) -> None:
    path = tmp_path / "labels.json"
    path.write_text(f'{{"version":1,"storyboard_sha256":"{_SHA256}",{payload}', encoding="utf-8")
    with pytest.raises(ValueError):
        read_labels(path, _SHA256, 1)


@pytest.mark.parametrize("version", [True, 1.0, "1", 2, None])
def test_read_labels_requires_integer_version_one(tmp_path: Path, version: object) -> None:
    path = tmp_path / "labels.json"
    path.write_text(
        json.dumps({"version": version, "storyboard_sha256": _SHA256, "labels": [None]}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="version"):
        read_labels(path, _SHA256, 1)


def test_read_labels_validates_storyboard_identity_and_input_budget(tmp_path: Path) -> None:
    path = tmp_path / "labels.json"
    document = {"version": 1, "storyboard_sha256": _SHA256, "labels": ["🌍" * 128]}
    path.write_text(json.dumps(document), encoding="utf-8")
    assert read_labels(path, _SHA256, 1) == ("🌍" * 128,)
    with pytest.raises(ValueError, match="does not match"):
        read_labels(path, "b" * 64, 1)
    with pytest.raises(ValueError, match="lowercase"):
        read_labels(path, _SHA256.upper(), 1)
    with pytest.raises(ValueError, match="sprite count"):
        read_labels(path, _SHA256, 262_145)
    with pytest.raises(ValueError, match="one label per"):
        read_labels(path, _SHA256, 2)
    path.write_bytes(b" " * 4096)
    with pytest.raises(ValueError, match="JSON input exceeds"):
        read_labels(path, _SHA256, 1)
