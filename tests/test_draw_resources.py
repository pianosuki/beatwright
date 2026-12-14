import json
from pathlib import Path

import pytest
from pytest import MonkeyPatch

from beatwright.compiler.worker import _write_result
from beatwright.runtime.resources import validate_scene_set


def test_empty_scene_set_is_read_only() -> None:
    result = validate_scene_set({})
    assert not result.draws and not result.assets and not result.sources
    assert result.to_report() == {
        "scene_count": 0,
        "drawable_count": 0,
        "unique_assets": 0,
        "decoded_pixels": 0,
        "reference_source_bytes": 0,
    }
    with pytest.raises(TypeError):
        result.draws["new"] = None


def test_worker_result_is_bounded_and_atomic(tmp_path: Path) -> None:
    path = tmp_path / "result.json"
    path.write_text("previous")
    with pytest.raises(ValueError, match="exceeds"):
        _write_result(path, {"text": '日本語\\"' * 10000}, limit=100)
    assert path.read_text() == "previous"
    assert list(tmp_path.iterdir()) == [path]
    value = {"text": '日本語\\"' * 10000, "values": [True, None, 1]}
    _write_result(path, value)
    assert json.loads(path.read_text()) == value


def test_scene_count_rejected_before_validation(monkeypatch: MonkeyPatch) -> None:
    import beatwright.runtime.scene as draw_scene

    def unexpected(_scene: object) -> None:
        raise AssertionError("should reject the set before validating scenes")

    monkeypatch.setattr(draw_scene, "validate_draw_scene", unexpected)
    scenes = {str(i): {"format": "beatwright.draw_scene"} for i in range(5)}
    with pytest.raises(ValueError, match="one to four"):
        validate_scene_set(scenes)


def test_published_build_rejects_mismatched_validated_set() -> None:
    from types import SimpleNamespace

    from beatwright.compiler.registry import PublishedBuild

    scenes = {"a": {"format": "beatwright.draw_scene", "id": "a"}}
    checked = SimpleNamespace(draws={"a": SimpleNamespace(raw="{}")})
    with pytest.raises(ValueError, match="does not match"):
        PublishedBuild(None, scenes, "", validated_set=checked)
