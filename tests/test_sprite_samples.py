"""Compare written linear sprites with independent analytical samples."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

import pytest

from beatwright.targets.osu.samples import sample_storyboard
from beatwright.targets.osu.set_budget import measure_set
from beatwright.targets.osu.stream import estimate_save

if TYPE_CHECKING:
    from pathlib import Path

_SOURCE = (
    b"[Events]\r\n//Storyboard Layer 0 (Background)\r\n"
    b'Sprite,Background,Centre,"sb/line.png",320,240\r\n'
    b" M,0,100,200,-0,240,100,240\r\n"
    b" V,0,100,200,1,2,2,3\r\n"
    b" F,0,100,250,1,1\r\n"
    b" R,0,100,200,0,1\r\n"
    b" C,0,100,100,255,0,0,255,0,0\r\n"
    b"//Storyboard Layer 1 (Fail)\r\n"
    b"//Storyboard Layer 2 (Pass)\r\n"
    b"//Storyboard Layer 3 (Foreground)\r\n"
    b"//Storyboard Layer 4 (Overlay)\r\n"
    b"//Storyboard Sound Samples\r\n"
)


def test_read_inclusive_lifetime_and_hold_last_value(tmp_path: Path) -> None:
    path = tmp_path / "original.osb"
    path.write_bytes(_SOURCE)
    report = sample_storyboard(path, (99, 100, 150, 250, 251))
    assert report.sha256 == hashlib.sha256(_SOURCE).hexdigest()
    assert [len(f.sprites) for f in report.frames] == [0, 1, 1, 1, 0]
    middle = report.frames[2].sprites[0]
    assert (middle.line, middle.name, middle.x, middle.y) == (3, "sb/line.png", 50, 240)
    assert (middle.w_scale, middle.h_scale, middle.angle) == (1.5, 2.5, 0.5)
    assert (middle.red, middle.green, middle.blue, middle.opacity) == (255, 0, 0, 1)
    assert report.frames[3].sprites[0].x == 100
    with pytest.raises(ValueError, match="sorted"):
        sample_storyboard(path, (2, 1))
    with pytest.raises(TypeError, match="integers"):
        sample_storyboard(path, (True,))
    with pytest.raises(ValueError, match="1024"):
        sample_storyboard(path, tuple(range(1025)))


def test_projected_rewrite_and_actual_archive_are_distinct(tmp_path: Path) -> None:
    path = tmp_path / "original.osb"
    path.write_bytes(_SOURCE)
    (tmp_path / "a.osu").write_bytes(b"music")
    actual = _SOURCE.replace(
        b"//Storyboard Layer 0", b"//Background and Video events\r\n//Storyboard Layer 0"
    )
    actual = (
        actual.replace(b",-0,", b",0,")
        .replace(b",250,1,1", b",250,1")
        .replace(b",100,100,255,0,0,255,0,0", b",100,,255,0,0")
    )
    estimate = estimate_save(path)
    assert estimate["projected_bytes"] == len(actual)
    assert estimate["source_bytes"] == len(_SOURCE)
    result = measure_set(tmp_path, project_save=True, raw_limit=len(_SOURCE) + 5)
    assert result["raw"]["margin_bytes"] == 0 and result["fits"]
    assert result["save_projection"]["raw"]["bytes"] == len(actual) + 5
    assert result["save_projection"]["raw"]["margin_bytes"] < 0
    assert path.read_bytes() == _SOURCE


def test_no_projection_for_an_unsupported_export(tmp_path: Path) -> None:
    path = tmp_path / "original.osb"
    path.write_bytes(_SOURCE.replace(b" M,0,", b" M,2,"))
    (tmp_path / "a.osu").touch()
    with pytest.raises(ValueError, match="line 4"):
        estimate_save(path)
    with pytest.raises(ValueError, match="line 4"):
        sample_storyboard(path, (150,))
    assert measure_set(tmp_path)["raw"]["bytes"] == len(_SOURCE)
