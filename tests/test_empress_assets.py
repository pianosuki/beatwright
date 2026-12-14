"""Every derived texture regenerates deterministically from the artwork."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.slow

ROOT = Path(__file__).resolve().parents[1] / "examples" / "the-empress"
ARTWORK = ROOT / "artwork"
MANIFEST = ROOT / "artwork-manifest.json"


def generator() -> object:
    path = ROOT / "template" / "scenes" / "assets_gen.py"
    spec = importlib.util.spec_from_file_location("empress_assets", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Path:
    output = tmp_path_factory.mktemp("assets") / "out"
    generator().generate(ARTWORK, output)
    return output


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_regeneration_matches_the_pinned_manifest(generated: Path) -> None:
    expected = json.loads(MANIFEST.read_text(encoding="utf-8"))
    actual = {path.name: digest(path) for path in generated.iterdir()}
    assert actual == expected


def test_owner_sources_pass_through_unchanged(generated: Path) -> None:
    for name in ("vignette.png", "in_the_darkness.png", "eyes_and_mouth.png", "eyes.png"):
        assert digest(generated / name) == digest(ARTWORK / name)


def test_native_storyboard_geometry_is_preserved(generated: Path) -> None:
    from PIL import Image

    with Image.open(generated / "wing_l.png") as wing:
        assert wing.size == (1920, 1080)
    with Image.open(generated / "chain-link-red.png") as chain:
        assert chain.size == (128, 269)
    with Image.open(generated / "energy-crimson-glow.png") as glow:
        assert glow.size == (512, 512)
