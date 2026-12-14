"""Check paint order when finished visits enter the spool out of order."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from beatwright.targets.osu.stream import compare_save, profile_storyboard, sprite_stream
from beatwright.targets.osu.visits import Pose, SpriteFormat, Visit

if TYPE_CHECKING:
    from pathlib import Path


def test_layer_birth_and_same_birth_tie_breaks(tmp_path: Path) -> None:
    path = tmp_path / "example.osb"
    fit = Visit.from_poses([Pose(t, 60, 40, 15, 15) for t in (10, 30)]).fit(
        SpriteFormat(texture=(10, 10))
    )
    with sprite_stream(tmp_path) as stream:
        cost = stream.sprite("last.png", fit, layer=1, birth=0)
        cost += stream.sprite("second.png", fit, birth=7)
        cost += stream.sprite("third.png", fit, birth=7)
        cost += stream.sprite("sb/first.png", fit, birth=3, colours=b" C,0,10,,255,0,0\r\n")
        totals = stream.write_new(path)
        with pytest.raises(ValueError, match="closed"):
            stream.sprite("extra.png", fit, birth=10)
    assert totals == profile_storyboard(path)
    assert totals["sprites"] == 4 and totals["commands"] == 13
    assert totals["source_bytes"] == cost + len(b"[Events]\r\n")
    assert [s.split('"')[1] for s in path.read_text().splitlines() if s.startswith("Sprite")] == [
        "sb/first.png",
        "second.png",
        "third.png",
        "last.png",
    ]
    assert compare_save(path, path)["equivalent"]
    assert list(tmp_path.iterdir()) == [path]


def test_no_partial_files_or_overwrites(tmp_path: Path) -> None:
    fit = Visit.from_poses([Pose(t, 60, 40, 15, 15) for t in (10, 30)]).fit(
        SpriteFormat(texture=(10, 10))
    )
    path = tmp_path / "sample.osb"
    with (
        sprite_stream(tmp_path, byte_limit=12) as stream,
        pytest.raises(ValueError, match="byte limit"),
    ):
        stream.sprite("too-long.png", fit, birth=1)
    with sprite_stream(tmp_path) as stream:
        with pytest.raises(ValueError, match="relative"):
            stream.sprite("../secret.png", fit, birth=1)
        with pytest.raises(ValueError, match="C commands"):
            stream.sprite("test.png", fit, birth=1, colours=b" P,0,0,1,A\r\n")
        stream.sprite("test.png", fit, birth=1)
        with pytest.raises((OSError, ValueError)):
            stream.write_new(path, suffix=b" P,0,10,30,A\r\n")
    assert not list(tmp_path.iterdir())
    path.write_bytes(b"keep")
    with sprite_stream(tmp_path) as stream:
        stream.sprite("test.png", fit, birth=1)
        with pytest.raises(FileExistsError):
            stream.write_new(path)
    assert path.read_bytes() == b"keep"


def test_failed_profile_leaves_the_spool_open_for_append_and_retry(tmp_path: Path) -> None:
    fit = Visit.from_poses(Pose(t, 60, 40, 15, 15) for t in (10, 30)).fit(
        SpriteFormat(texture=(10, 10))
    )
    path = tmp_path / "retry.osb"
    with sprite_stream(tmp_path) as stream:
        stream.sprite("second.png", fit, birth=2)
        stream.sprite("first.png", fit, birth=1)
        with pytest.raises(OSError, match="unsupported storyboard command"):
            stream.write_new(path, suffix=b" P,0,10,30,A\r\n")
        assert not list(tmp_path.iterdir())
        # The attempted write reads "second" before "first" and leaves
        # the read cursor before the end of the spool.
        stream.sprite("third.png", fit, birth=3)
        assert stream.write_new(path)["sprites"] == 3
    headers = [row for row in path.read_text().splitlines() if row.startswith("Sprite")]
    assert [row.split('"')[1] for row in headers] == ["first.png", "second.png", "third.png"]
