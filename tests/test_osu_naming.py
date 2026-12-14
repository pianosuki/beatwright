"""The osu! storyboard filename follows the imported mapset metadata."""

from __future__ import annotations

import pytest

from beatwright.targets.osu.naming import osb_stem, validate_stem


def test_osb_stem_uses_imported_metadata() -> None:
    project = {
        "name": "Demo",
        "source": {"adapter": "osu", "artist": "Artist", "title": "Title", "creator": "Mapper"},
    }
    assert osb_stem(project) == "Artist - Title (Mapper)"


def test_osb_stem_falls_back_without_imported_metadata() -> None:
    assert osb_stem({"name": "Demo", "source": {"adapter": "manual"}}) == "beatwright"


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "a\\b", "x" * 201])
def test_validate_stem_rejects_a_path(name: str) -> None:
    with pytest.raises(ValueError):
        validate_stem(name)
