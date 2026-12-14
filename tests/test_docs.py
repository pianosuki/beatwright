"""The documentation gate runs with the test suite."""

from __future__ import annotations

import sys
from pathlib import Path

from beatwright.capabilities import EXIT_CODES

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import build_docs  # noqa: E402
import check_docs  # noqa: E402


def test_generated_pages_are_current() -> None:
    assert build_docs.main(["--check"]) == 0


def test_links_and_reachability() -> None:
    assert check_docs.check() == []


def test_the_exit_codes_are_documented() -> None:
    text = (ROOT / "docs" / "reference" / "environment.md").read_text(encoding="utf-8")
    for code in EXIT_CODES:
        assert f"| `{code}`" in text, code


def test_author_reference_lists_enum_members_and_resolves_type_aliases() -> None:
    from beatwright.author import ColorSpace, DataValue, Ease, SceneNode

    for enum in (ColorSpace, Ease):
        text = build_docs.signature_text(enum.__name__, enum)
        assert text.splitlines() == [f"{enum.__name__}.{name}" for name in enum.__members__]
    assert "Rect | Image" in build_docs.signature_text("SceneNode", SceneNode)
    assert "tuple[DataValue, ...]" in build_docs.signature_text("DataValue", DataValue)
