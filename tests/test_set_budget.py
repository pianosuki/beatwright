"""Separate raw upload accounting, archive bytes and the editor's actual rewrite."""

from __future__ import annotations

import hashlib
import zipfile
from typing import TYPE_CHECKING

import pytest

from beatwright.targets.osu.set_budget import measure_set

if TYPE_CHECKING:
    from pathlib import Path


def test_set_is_measured_from_the_exact_archived_bytes(tmp_path: Path) -> None:
    root = tmp_path / "media"
    package = tmp_path / "delivery"
    target = tmp_path / "test.osz"
    root.mkdir()
    (root / "track.osu").write_bytes(b"chart")
    (root / "audio.mp3").write_bytes(b"A" * 2500)
    (root / ".private").write_bytes(b"ignore")
    (package / "sb").mkdir(parents=True)
    (package / "sb/image.png").write_bytes(b"texture")
    (package / "chart.osb").write_bytes(b"board")
    options = measure_set(root, delivery=package, output=target, raw_limit=2516, archive_limit=1024)
    assert not options["fits"]
    assert options["raw"] == {"bytes": 2517, "limit_bytes": 2516, "margin_bytes": -1}
    assert options["raw_by_kind"] == {"audio": 2500, "maps": 5, "sprites": 7, "storyboard": 5}
    assert options["archive"]["margin_bytes"] == 1024 - target.stat().st_size > 0
    assert options["archive"]["sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
    with zipfile.ZipFile(target) as z:
        assert z.namelist() == sorted(options["members"])
        assert sorted(z.namelist()) == ["audio.mp3", "chart.osb", "sb/image.png", "track.osu"]
        for item in z.infolist():
            assert options["members"][item.filename] == {
                "bytes": item.file_size,
                "compressed_bytes": item.compress_size,
                "sha256": hashlib.sha256(z.read(item)).hexdigest(),
            }
    assert measure_set(root, delivery=package)["archive"]["sha256"] == options["archive"]["sha256"]
    assert measure_set(root, delivery=package, raw_limit=2517)["fits"]
    with pytest.raises(ValueError, match="new"):
        measure_set(root, delivery=package, output=target)
    with pytest.raises(ValueError, match="outside"):
        measure_set(root, delivery=package, output=root / "invalid.osz")
    assert not (root / "invalid.osz").exists()


@pytest.mark.parametrize("name", ["bad\\file.wav", "COM1.ogg", "trailing.", "Nul", "bad?beat.ogg"])
def test_unsupported_member_names_cannot_hide_in_the_archive(tmp_path: Path, name: str) -> None:
    (tmp_path / "chart.osu").touch()
    (tmp_path / name).touch()
    with pytest.raises(ValueError, match="Unsafe"):
        measure_set(tmp_path)


def test_merged_directories_cannot_overwrite_one_another(tmp_path: Path) -> None:
    root = tmp_path / "media"
    package = tmp_path / "delivery"
    root.mkdir()
    (root / "track.osu").touch()
    (package / "sb").mkdir(parents=True)
    (package / "sb/a.png").touch()
    (package / "new.osb").touch()
    (root / "SB").touch()
    with pytest.raises(ValueError, match="collision"):
        measure_set(root, delivery=package)
    (root / "SB").unlink()
    (root / "sb").mkdir()
    (root / "sb/A.png").touch()
    with pytest.raises(ValueError, match="collision"):
        measure_set(root, delivery=package)
    (root / "sb/A.png").unlink()
    (root / "another.osb").touch()
    with pytest.raises(ValueError, match="at most one"):
        measure_set(root, delivery=package)
    (root / "another.osb").unlink()
    (root / "file").symlink_to(package / "sb/a.png")
    with pytest.raises(ValueError, match="linked"):
        measure_set(root)
    (root / "file").unlink()
    with pytest.raises(ValueError, match="separate"):
        measure_set(root, delivery=root / "sb")
    (package / "private.txt").touch()
    with pytest.raises(ValueError, match="Unexpected"):
        measure_set(root, delivery=package)
