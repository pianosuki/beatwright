"""Check that every declared version comes from the Cargo workspace.

Compare the version in `Cargo.toml` with the changelog, dependency pins and
lock file. If HEAD has an exact tag, check that tag too.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[1]
VERSION = re.compile(r"(?<![\d.])v?\d+\.\d+\.\d+(?![\d.])")


def version() -> str:
    """Read the workspace version from Cargo."""
    document = tomllib.loads((ROOT / "Cargo.toml").read_text())
    return cast(str, document["workspace"]["package"]["version"])


def project(path: Path) -> dict[str, Any]:
    """Read one pyproject document."""
    return tomllib.loads(path.read_text())


def locked_versions() -> dict[str, str | None]:
    """Map package names to lockfile versions, using None for dynamic versions."""
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    return {item["name"]: item.get("version") for item in lock["package"]}


def tagged_version() -> str | None:
    """Return the exact tag on HEAD, or None when HEAD is untagged."""
    result = subprocess.run(
        ["git", "describe", "--tags", "--exact-match", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else None


def check() -> list[str]:
    """Return every disagreement with the Cargo version."""
    expected = version()
    problems: list[str] = []
    core = project(ROOT / "pyproject.toml")["project"]
    engine = project(ROOT / "packages" / "beatwright-engine" / "pyproject.toml")["project"]
    if "version" in core:
        problems.append("pyproject.toml declares a static version")
    if "version" not in core.get("dynamic", []):
        problems.append('pyproject.toml does not declare dynamic = ["version"]')
    if "version" in engine:
        problems.append("the engine pyproject declares a static version")
    if "version" not in engine.get("dynamic", []):
        problems.append('the engine pyproject does not declare dynamic = ["version"]')
    pin = f"beatwright-engine=={expected}"
    extras = core.get("optional-dependencies", {})
    if pin not in extras.get("engine", []):
        problems.append(f"the engine extra does not pin {pin}")
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    heading = re.compile(
        rf"^## \[?{re.escape(expected)}\]?(?: - \d{{4}}-\d{{2}}-\d{{2}})?$",
        re.MULTILINE,
    )
    if not heading.search(changelog):
        problems.append(f"CHANGELOG.md has no {expected} heading")
    locked = locked_versions()
    for name in ("beatwright", "beatwright-engine"):
        if name not in locked:
            problems.append(f"uv.lock does not record {name}")
        elif locked[name] not in (None, expected):
            problems.append(f"uv.lock records {name} {locked[name]}, not {expected}")
    source = (ROOT / "src" / "beatwright" / "__init__.py").read_text(encoding="utf-8")
    if re.search(r'^__version__ = "\d', source, re.MULTILINE):
        problems.append("beatwright.__version__ is hardcoded")
    engine_license = ROOT / "packages" / "beatwright-engine" / "LICENSE"
    if engine_license.read_bytes() != (ROOT / "LICENSE").read_bytes():
        problems.append("packages/beatwright-engine/LICENSE differs from LICENSE")
    tag = tagged_version()
    if tag is not None and tag != f"v{expected}":
        problems.append(f"HEAD is tagged {tag}, not v{expected}")
    for path in [ROOT / "README.md", *(ROOT / "docs").rglob("*.md")]:
        if path.parent.name == "releases":
            continue
        in_fence = False
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line.startswith("```"):
                in_fence = not in_fence
                continue
            if not in_fence and VERSION.search(line):
                problems.append(f"{path.relative_to(ROOT)}:{number}: hardcoded version")
    return problems


def main() -> int:
    """Print each disagreement and fail when any exists."""
    problems = check()
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
