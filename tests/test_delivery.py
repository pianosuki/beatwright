from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from pytest import MonkeyPatch

from beatwright.model import JsonObject
from beatwright.project import init_project
from beatwright.targets.delivery import validate_output


def _delivery(tmp_path: Path) -> tuple[Path, Path, JsonObject]:
    directory = tmp_path / "project"
    project = init_project(directory, "Safety")
    output = tmp_path / "delivery"
    output.mkdir()
    (output / "video.mp4").write_bytes(b"generated")
    (output / "manifest.json").write_text(
        json.dumps(
            {
                "target": "video",
                "video_sha256": hashlib.sha256(b"generated").hexdigest(),
            }
        )
    )
    return directory, output, project


def test_delivery_rejects_wrong_target_extra_files_and_modified_output(tmp_path: Path) -> None:
    directory, output, project = _delivery(tmp_path)
    validate_output(directory, output, project, "video")
    with pytest.raises(ValueError, match="different delivery target"):
        validate_output(directory, output, project, "osu")
    (output / "notes.txt").write_text("keep")
    with pytest.raises(ValueError, match="unrecognized"):
        validate_output(directory, output, project, "video")
    assert (output / "notes.txt").read_text() == "keep"
    (output / "notes.txt").unlink()
    (output / "video.mp4").write_bytes(b"user edit")
    with pytest.raises(ValueError, match="modified"):
        validate_output(directory, output, project, "video")


def test_delivery_rejects_source_media_and_mapset_overlap(tmp_path: Path) -> None:
    directory, output, project = _delivery(tmp_path)
    project["media"]["audio_path"] = str(output / "video.mp4")
    with pytest.raises(ValueError, match="source media"):
        validate_output(directory, output, project, "video")
    project["media"]["audio_path"] = str(
        (output / "video.mp4").relative_to(directory, walk_up=True)
    )
    with pytest.raises(ValueError, match="source media"):
        validate_output(directory, output, project, "video")
    project["media"]["audio_path"] = None
    project["source"] = {
        "adapter": "osu",
        "source_path": str(tmp_path / "Songs" / "map" / "song.osu"),
    }
    with pytest.raises(ValueError, match="mapset"):
        validate_output(directory, tmp_path / "Songs" / "map" / "new-output", project, "video")


def test_delivery_rejects_linked_and_unrecognized_directories(tmp_path: Path) -> None:
    directory, output, project = _delivery(tmp_path)
    (output / "private").mkdir()
    with pytest.raises(ValueError, match="unrecognized"):
        validate_output(directory, output, project, "video")
    (output / "private").rmdir()
    (output / "linked").symlink_to(directory, target_is_directory=True)
    with pytest.raises(ValueError, match="unrecognized"):
        validate_output(directory, output, project, "video")


def test_output_recovery_restores_previous_delivery_after_stop(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    import os

    from beatwright.targets.delivery import preflight_output, publish_output

    directory, output, project = _delivery(tmp_path)
    stage = tmp_path / "new-delivery"
    stage.mkdir()
    replace = os.replace

    def stop_after_saving_previous(source: Path, target: Path) -> None:
        if source == stage and target == output:
            raise KeyboardInterrupt
        replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", stop_after_saving_previous)
        with pytest.raises(KeyboardInterrupt):
            publish_output(directory, output, project, "video", stage)
    assert not output.exists()
    preflight_output(directory, output, project, "video")
    assert (output / "video.mp4").read_bytes() == b"generated"
    validate_output(directory, output, project, "video")
    assert stage.is_dir()


def test_output_recovery_keeps_new_delivery_after_install(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from beatwright.targets import delivery

    directory, output, project = _delivery(tmp_path)
    stage = tmp_path / "new-delivery"
    stage.mkdir()
    (stage / "video.mp4").write_bytes(b"replacement")
    (stage / "manifest.json").write_text(
        json.dumps({"target": "video", "video_sha256": hashlib.sha256(b"replacement").hexdigest()})
    )

    def stop_before_disposal(_: Path) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(delivery, "_retire_publication", stop_before_disposal)
        with pytest.raises(KeyboardInterrupt):
            delivery.publish_output(directory, output, project, "video", stage)
    assert (output / "video.mp4").read_bytes() == b"replacement"
    delivery.preflight_output(directory, output, project, "video")
    delivery.validate_output(directory, output, project, "video")
    assert not delivery._publication_directory(output).exists()
