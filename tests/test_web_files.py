"""The browser and server share the same list of files."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from beatwright import web_files

ROOT = Path(__file__).resolve().parents[1]
SHARED = ROOT / "src" / "beatwright" / "preview" / "web" / "shared-scene.js"
CONSUMERS = re.compile(r"const consumerFiles = \[(.*?)\];", re.DOTALL)


def test_the_browser_consumer_list_matches_the_manifest() -> None:
    match = CONSUMERS.search(SHARED.read_text(encoding="utf-8"))
    assert match is not None
    names = tuple(re.findall(r'"([^"]+)"', match.group(1)))
    assert names == web_files.SHARED_SCRIPTS


def test_the_manifest_lists_the_page_sources() -> None:
    preview = ROOT / "src" / "beatwright" / "preview" / "web"
    lyrics = ROOT / "src" / "beatwright" / "lyrics" / "web"

    def resolve(root: Path, name: str) -> Path:
        local = root / name
        return local if local.is_file() else web_files.SHARED_ROOT / name

    for name in web_files.PREVIEW_PAGES:
        if not name.endswith(".js"):
            assert resolve(preview, name).is_file(), name
    for name in web_files.LYRICS_PAGES:
        if not name.endswith(".js"):
            assert resolve(lyrics, name).is_file(), name
    assert (web_files.SHARED_ROOT / "grid.css").is_file()


def test_the_build_hook_checks_every_generated_script() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    artifacts = {
        path.removeprefix("src/beatwright/")
        for path in pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["artifacts"]
    }
    assert artifacts == set(web_files.GENERATED_SCRIPTS)


def test_every_generated_asset_is_built() -> None:
    missing = [str(path) for path in web_files.generated_assets() if not path.is_file()]
    assert missing == []


def test_lyrics_scripts_only_build_in_the_lyrics_page() -> None:
    preview = ROOT / "src" / "beatwright" / "preview" / "web"
    assert list(preview.glob("lyrics*.js")) == []
