"""The payloads the servers send match the interfaces the browser declares."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from beatwright.compiler.config import configure_scenes
from beatwright.lyrics.state import lyrics_state
from beatwright.preview.app import create_app
from beatwright.project import init_project

ROOT = Path(__file__).resolve().parents[1]
INTERFACE = re.compile(r"^(?:export )?interface (\w+) \{\n(.*?)^\}", re.DOTALL | re.MULTILINE)
FIELD = re.compile(r"^  (\w+)(\??):")


def interfaces(path: Path) -> dict[str, tuple[set[str], set[str]]]:
    """Required and optional field names for every interface in one file."""
    found: dict[str, tuple[set[str], set[str]]] = {}
    for match in INTERFACE.finditer(path.read_text(encoding="utf-8")):
        required: set[str] = set()
        optional: set[str] = set()
        for line in match.group(2).splitlines():
            field = FIELD.match(line)
            if field:
                (optional if field.group(2) else required).add(field.group(1))
        found[match.group(1)] = (required, optional)
    return found


def check(
    payload: dict[str, object],
    name: str,
    types: dict[str, tuple[set[str], set[str]]],
    *,
    exact: bool,
) -> None:
    required, optional = types[name]
    missing = required - set(payload)
    assert not missing, f"{name} is missing {sorted(missing)}"
    if exact:
        undeclared = set(payload) - required - optional
        assert not undeclared, f"{name} has undeclared keys {sorted(undeclared)}"


def project(tmp_path: Path) -> Path:
    directory = tmp_path / "作品"
    init_project(directory, "言葉の海")
    (directory / "scenes" / "main.py").write_text(
        "from beatwright.author import Scene, Rect, at_ms\n"
        "def build(ctx):\n"
        "    return Scene('main', ctx.canvas, (\n"
        "        Rect('shape', (at_ms(0), at_ms(1000)), 20, 20, '#123456'),\n"
        "    ), compositing_profile='encoded_srgb_source_over_v1')\n",
        encoding="utf-8",
    )
    configure_scenes(directory, 0, ("scenes.main",), ("scenes", "data"))
    return directory


def test_the_preview_state_matches_its_declared_shape(tmp_path: Path) -> None:
    app = create_app(project(tmp_path))
    app.state.scene_registry.refresh()
    client = TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))
    state = client.get("/api/preview-state").json()
    types = interfaces(ROOT / "web" / "contracts.d.ts")
    check(state, "PreviewState", types, exact=True)
    check(state["build"], "PreviewBuild", types, exact=True)
    check(state["project"], "Project", types, exact=False)
    assert state["scenes"]
    for descriptor in state["scenes"]:
        check(descriptor, "SceneDescriptor", types, exact=False)
    check(state["shared_engine"], "SharedEngine", types, exact=True)


def test_the_editor_state_matches_its_declared_shape(tmp_path: Path) -> None:
    state = lyrics_state(project(tmp_path))
    types = interfaces(ROOT / "web" / "lyrics-types.ts")
    check(state, "State", types, exact=True)
    check(state["project"], "ProjectState", types, exact=True)
