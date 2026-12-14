"""Check that package version declarations match the Cargo workspace."""

from __future__ import annotations

import io
import re
import tomllib
import zipfile
from pathlib import Path

import pytest

import beatwright

ROOT = Path(__file__).resolve().parents[1]


def _table(path: Path, *keys: str) -> dict[str, object]:
    value: object = tomllib.loads(path.read_text(encoding="utf-8"))
    for key in keys:
        assert isinstance(value, dict)
        value = value[key]
    assert isinstance(value, dict)
    return value


def test_cargo_is_the_single_version_authority() -> None:
    version = _table(ROOT / "Cargo.toml", "workspace", "package")["version"]
    assert beatwright.__version__ == version
    core = _table(ROOT / "pyproject.toml", "project")
    assert "version" not in core
    assert "version" in core["dynamic"]
    engine = _table(ROOT / "packages" / "beatwright-engine" / "pyproject.toml", "project")
    assert "version" not in engine
    assert "version" in engine["dynamic"]
    extras = _table(ROOT / "pyproject.toml", "project", "optional-dependencies")
    assert extras["engine"] == [f"beatwright-engine=={version}"]


def test_changelog_has_one_heading_per_release() -> None:
    version = _table(ROOT / "Cargo.toml", "workspace", "package")["version"]
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    heading = re.compile(
        rf"^## \[?{re.escape(version)}\]?(?: - \d{{4}}-\d{{2}}-\d{{2}})?$",
        re.MULTILINE,
    )
    assert heading.search(changelog)


def test_engine_wheel_enforces_both_python_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    from build_release import check_metadata, version

    name = "beatwright-engine"
    folder = "beatwright_engine.dist-info"
    policy = _table(ROOT / "packages" / name / "pyproject.toml", "project")["requires-python"]
    assert isinstance(policy, str)
    tag = "cp315-cp315-manylinux_2_34_x86_64"

    def verify(headers: str) -> None:
        with zipfile.ZipFile(io.BytesIO(), "w") as archive:
            archive.writestr(
                f"{folder}/METADATA", f"Name: {name}\nVersion: {version()}\n{headers}\n"
            )
            archive.writestr(f"{folder}/WHEEL", f"Wheel-Version: 1.0\nTag: {tag}\n")
            archive.writestr(f"{folder}/licenses/LICENSE", "test")
            check_metadata(archive, name, policy, tag)

    verify("Requires-Python: <3.16, >=3.15")
    for headers in (
        "",
        "Requires-Python: >=3.15",
        "Requires-Python: <3.16",
        f"Requires-Python: {policy}\nRequires-Python: {policy}",
    ):
        with pytest.raises(ValueError, match="Requires-Python"):
            verify(headers)
