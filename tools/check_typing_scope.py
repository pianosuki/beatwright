"""Check the list of modules outside strict typing.

`[tool.mypy].files` names the modules checked with `--strict`. Modules outside
that list must appear in `tools/typing-baseline.txt`. The check fails if an
unchecked module is missing from the baseline. It also fails if an entry
refers to a module that has gained strict checks or no longer exists.
"""

from __future__ import annotations

import sys
import tomllib
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "tools" / "typing-baseline.txt"
PACKAGE = ROOT / "src" / "beatwright"


def configured_files() -> list[str]:
    """Return the paths named by `[tool.mypy].files`."""
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    files = config["tool"]["mypy"]["files"]
    if not isinstance(files, list):
        raise TypeError("[tool.mypy].files must be a list")
    return [str(path) for path in files]


def covered_modules(paths: list[str]) -> set[str]:
    """Expand configured files and directories into package-relative modules."""
    covered: set[str] = set()
    for entry in paths:
        path = ROOT / entry
        candidates: Iterable[Path] = path.rglob("*.py") if path.is_dir() else [path]
        for candidate in candidates:
            if candidate.is_file():
                covered.add(candidate.relative_to(ROOT).as_posix())
    return covered


def package_modules() -> set[str]:
    """Return every module in the shipped package."""
    return {path.relative_to(ROOT).as_posix() for path in PACKAGE.rglob("*.py")}


def main() -> int:
    """Report unlisted modules and stale baseline entries."""
    covered = covered_modules(configured_files())
    modules = package_modules()
    baseline = {
        line.strip()
        for line in BASELINE.read_text().splitlines()
        if line.strip() and line[0] != "#"
    }
    unchecked = modules - covered
    problems: list[str] = []
    for module in sorted(unchecked - baseline):
        problems.append(f"not type-checked and not in the baseline: {module}")
    for module in sorted(baseline & covered):
        problems.append(f"in the baseline but now checked; remove it: {module}")
    for module in sorted(baseline - modules):
        problems.append(f"baseline entry no longer exists: {module}")
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print(
            f"{len(problems)} typing-scope problem(s); checked {len(modules & covered)}"
            f" of {len(modules)} modules",
            file=sys.stderr,
        )
        return 1
    print(f"typing scope: {len(modules & covered)} of {len(modules)} modules checked strictly")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
