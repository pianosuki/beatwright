from __future__ import annotations

import json
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture
def checker(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    return import_module("check_example_api")


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    _write(
        tmp_path,
        "src/beatwright/author/__init__.py",
        'raise AssertionError("the scanner must not import this file")\n__all__ = ["Scene", "Instant"]\n',
    )
    _write(
        tmp_path,
        "src/beatwright/project/templates.py",
        "from beatwright.model import JsonObject\n"
        'SCENE = "from beatwright.author import Scene\\n"\n'
        'SOURCES = {"scene": SCENE, "clock": "from beatwright.project.clock import rational\\n"}\n',
    )
    return tmp_path


def _write(root: Path, name: str, content: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_inventory_groups_named_imports_by_support(
    checker: ModuleType, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        checkout,
        "examples/nested/scene.py",
        "from typing import TYPE_CHECKING\n"
        "import beatwright_extra\n"
        "from .beatwright import helper\n"
        "from beatwright.author import Scene as MainScene, Instant\n"
        "from beatwright.author.paths import PathFrame\n"
        "from beatwright.build import CompileReceipt, compile_timeline, export_video, package_osu\n"
        "from beatwright.frames import open_timeline\n"
        "from beatwright.project import init_project\n"
        "from beatwright.project.assets import import_image\n"
        "if TYPE_CHECKING:\n"
        "    from beatwright.targets.osu.beams import Beam as SpriteBeam\n"
        "raise AssertionError('the scanner must not run examples')\n",
    )
    _write(checkout, "examples/__pycache__/ignored.py", "import beatwright.compiler\n")
    assert checker.main(["--json"], root=checkout) == 0
    result = capsys.readouterr()
    assert result.err == ""
    report = json.loads(result.out)
    assert report["scanned"] == 3
    imports = report["imports"]
    assert imports["beatwright.author"]["Scene"] == {
        "status": "public",
        "locations": ["examples/nested/scene.py:4", "init/scene:1"],
    }
    assert imports["beatwright.project.clock"]["rational"]["locations"] == ["init/clock:1"]
    assert imports["beatwright.targets.osu.beams"] == {
        "Beam": {"status": "edge_sprite", "locations": ["examples/nested/scene.py:11"]}
    }
    assert "beatwright_extra" not in imports
    assert "beatwright.model" not in imports


def test_rejects_private_unsupported_unchecked_and_star_imports(
    checker: ModuleType, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        checkout,
        "examples/scene.py",
        "import json, beatwright.author as author\n"
        "from beatwright.compiler.config import configure_scenes\n"
        "from beatwright.model.temporal import Instant\n"
        "from beatwright.author import *\n"
        "from beatwright.author import (\n"
        "    _LOCAL_MS as clock,\n"
        "    identifier,\n"
        "    paths,\n"
        ")\n"
        "from beatwright.author._private import value\n"
        "from beatwright.targets.osu.stream import StreamStats\n"
        "from beatwright import author\n",
    )
    _write(
        checkout,
        "src/beatwright/project/templates.py",
        'SOURCES = {"scene": "\\nfrom beatwright.frames import private_reader"}\n',
    )
    assert checker.main(["--json"], root=checkout) == 1
    result = capsys.readouterr()
    for line, problem in [
        (1, "unchecked module import of beatwright.author"),
        (2, "unsupported Beatwright module beatwright.compiler.config"),
        (3, "unsupported Beatwright module beatwright.model.temporal"),
        (4, "star import from beatwright.author"),
        (6, "private Beatwright name beatwright.author._LOCAL_MS"),
        (7, "unsupported Beatwright name beatwright.author.identifier"),
        (8, "unsupported Beatwright name beatwright.author.paths"),
        (10, "private Beatwright module beatwright.author._private"),
        (11, "unsupported Beatwright name beatwright.targets.osu.stream.StreamStats"),
        (12, "unsupported Beatwright module beatwright (import of beatwright.author)"),
    ]:
        assert any(
            diagnostic.startswith(f"examples/scene.py:{line}: {problem}")
            for diagnostic in result.err.splitlines()
        )
    assert (
        "init/scene:2: unsupported Beatwright name beatwright.frames.private_reader" in result.err
    )
    imports = json.loads(result.out)["imports"]
    assert imports["beatwright.author"]["<module>"]["status"] == "unsupported"


def test_documented_effects_binding_requires_approved_attribute_reads(
    checker: ModuleType, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        checkout,
        "examples/effects.py",
        "from beatwright.author import effects as fx\n"
        "sample = fx.sample\n"
        "if True:\n"
        "    fx._simplify()\n"
        "    fx.Curve()\n"
        "alias = fx\n",
    )
    assert checker.main(["--json"], root=checkout) == 1
    result = capsys.readouterr()
    assert json.loads(result.out)["imports"]["beatwright.author.effects"]["sample"] == {
        "status": "public",
        "locations": ["examples/effects.py:2"],
    }
    assert (
        "examples/effects.py:4: private Beatwright name beatwright.author.effects._simplify"
        in result.err
    )
    assert (
        "examples/effects.py:5: unsupported Beatwright name beatwright.author.effects.Curve"
        in result.err
    )
    assert (
        "examples/effects.py:6: unchecked module import of beatwright.author.effects" in result.err
    )


def test_reports_example_and_template_syntax_errors(
    checker: ModuleType, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(checkout, "examples/broken.py", "from beatwright.author import (\n")
    _write(checkout, "src/beatwright/project/templates.py", 'SOURCES = {"scene": "from ?"}\n')
    assert checker.main([], root=checkout) == 1
    errors = capsys.readouterr().err
    assert "examples/broken.py:1:" in errors
    assert "init/scene:1:" in errors


def test_wheel_check_uses_recorded_install_and_reports_missing_symbol(
    checker: ModuleType,
    checkout: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write(
        checkout,
        "src/beatwright/project/templates.py",
        'SOURCES = {"scene": "from beatwright.author import Scene"}\n',
    )
    monkeypatch.setattr(checker, "PUBLIC", {})
    monkeypatch.setattr(checker, "EDGE_SPRITE", {})
    install = checkout / "site-packages"
    path = _write(install, "beatwright/author/__init__.py", "")
    _write(install, "beatwright-99.dist-info/METADATA", "Name: beatwright\nVersion: 99\n")
    _write(install, "beatwright-99.dist-info/RECORD", "beatwright/author/__init__.py,,\n")
    monkeypatch.syspath_prepend(str(install))
    module = ModuleType("beatwright.author")
    module.__file__ = str(path)
    module.__dict__.update(Scene=object(), Instant=object())

    def import_installed(name: str) -> ModuleType:
        assert name == "beatwright.author"
        return module

    monkeypatch.setattr(checker, "import_module", import_installed)
    assert checker.main(["--check-wheel"], root=checkout) == 0
    del module.__dict__["Scene"]
    assert checker.main(["--check-wheel"], root=checkout) == 1
    assert (
        "init/scene:1: cannot resolve installed beatwright.author.Scene" in capsys.readouterr().err
    )
    module.__file__ = str(checkout / "src/beatwright/author/__init__.py")
    assert checker.main(["--check-wheel"], root=checkout) == 1
    assert "beatwright.author resolved outside the installed wheel" in capsys.readouterr().err
