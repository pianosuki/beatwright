"""Check tracked paths, document titles and links against the naming rules.

The rules cover files listed by `git ls-files`. The tables below and
`tools/names-baseline.txt` record the exceptions. Stale entries fail the check.
"""

from __future__ import annotations

import json
import re
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "tools" / "names-baseline.txt"

DIR_NAME = re.compile(r"^[a-z0-9][a-z0-9.-]*$")
PYTHON_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")
RUST_NAME = re.compile(r"^[a-z0-9_]+$")
TEXT_NAME = re.compile(r"^[a-z0-9][a-z0-9.-]*$")
TEST_NAME = re.compile(r"^test_[a-z0-9_]+$")
WHEEL_NAME = re.compile(
    r"^beatwright(_[a-z0-9]+)*-\d+\.\d+\.\d+(-[a-z0-9][a-z0-9_.-]*)?\.whl(\.sha256)?$"
)
ARCHIVE_NAME = re.compile(r"^beatwright(-[a-z0-9]+)*-\d+\.\d+\.\d+\.zip(\.sha256)?$")
FORBIDDEN_TEST_WORDS = {"challenge", "final", "new", "old", "temp", "backup", "copy", "misc"}

# GitHub requires these directory or file names.
DIR_ALLOW = {".github/ISSUE_TEMPLATE": "name required by GitHub"}
PATH_ALLOW = {".github/pull_request_template.md": "name required by GitHub"}
BASE_ALLOW = {
    "README.md": "conventional readme",
    "AGENTS.md": "conventional agent guide",
    "CHANGELOG.md": "conventional changelog",
    "CONTRIBUTING.md": "conventional contributor guide",
    "SECURITY.md": "conventional security policy",
    "Cargo.toml": "Cargo manifest name",
    "OFL.txt": "SIL Open Font License file name",
    "BEATWRIGHT-PATCH.md": "vendor patch record",
    "THIRD-PARTY-NOTICES.md": "conventional notices file",
}
TITLES = {
    "docs/index.md": "Beatwright documentation",
    "docs/architecture/overview.md": "Architecture overview",
    "docs/architecture/preview.md": "Preview",
    "docs/architecture/lyrics-editor.md": "Lyric editor",
    "docs/architecture/adr/index.md": "Architecture decision records",
    "docs/guides/install.md": "Install",
    "docs/guides/first-scene.md": "First scene",
    "docs/guides/authoring.md": "Authoring",
    "docs/guides/preview-and-export.md": "Preview and export",
    "docs/guides/timing-lyrics.md": "Timing lyrics",
    "docs/guides/audition-in-osu.md": "Audition in osu!",
    "docs/guides/release-checklist.md": "Release checklist",
    "docs/reference/cli.md": "CLI reference",
    "docs/reference/author-api.md": "Authoring API",
    "docs/reference/project-files.md": "Project files",
    "docs/reference/environment.md": "Environment",
    "docs/reference/fidelity.md": "Fidelity",
    "docs/reference/lyrics-editor.md": "Lyric editor reference",
    "docs/reference/glossary.md": "Glossary",
}
LINK = re.compile(r"\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
FENCE = re.compile(r"^```")


def tracked() -> list[str]:
    """Return the tracked paths as POSIX strings."""
    raw = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    return sorted(path for path in raw.decode().split("\0") if path)


def baseline() -> set[tuple[str, str]]:
    """Read the baseline exceptions as `(rule, path)` pairs."""
    entries: set[tuple[str, str]] = set()
    for line in BASELINE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            rule, path = line.split("\t", 1)
            entries.add((rule, path))
    return entries


def check_paths(paths: list[str]) -> list[tuple[str, str]]:
    """Apply N1 to N5 to every tracked path."""
    problems: list[tuple[str, str]] = []
    for path in paths:
        parts = path.split("/")
        for part in parts:
            if " " in part or not part.isascii():
                problems.append(("N1", path))
        for index, part in enumerate(parts[:-1]):
            directory = "/".join(parts[: index + 1])
            probe = part.lstrip(".")
            if DIR_NAME.match(probe) or directory in DIR_ALLOW:
                continue
            if "_" in probe:
                allowed = directory.startswith("vendor/") or (
                    (ROOT / directory / "__init__.py").is_file()
                )
                if not allowed:
                    problems.append(("N3", path))
            else:
                problems.append(("N2", path))
        name = parts[-1]
        if path in PATH_ALLOW or name in BASE_ALLOW or path.startswith("vendor/"):
            continue
        stem, dot, extension = name.rpartition(".")
        if not dot:
            continue
        probe = stem.lstrip(".")
        if extension in {"py", "pyi"}:
            valid = PYTHON_NAME.match(probe)
        elif extension == "rs":
            valid = RUST_NAME.match(probe)
        elif extension in {"ts", "mts", "cjs", "mjs", "js", "md", "toml", "json"}:
            valid = TEXT_NAME.match(probe)
        else:
            continue
        if not valid:
            problems.append(("N4", path))
        if path.startswith("tests/test_") and path.count("/") == 1 and extension == "py":
            words = set(stem.split("_"))
            if (
                not TEST_NAME.match(stem)
                or re.search(r"\d{8}", stem)
                or words & FORBIDDEN_TEST_WORDS
            ):
                problems.append(("N5", path))
    return problems


def check_artifacts() -> list[tuple[str, str]]:
    """Apply N6 to the artifacts in `dist/` when it exists."""
    problems: list[tuple[str, str]] = []
    directory = ROOT / "dist"
    if not directory.is_dir():
        return problems
    for path in sorted(directory.iterdir()):
        if (
            path.is_dir()
            or path.name in {"constraints.txt", "dependencies.txt"}
            or path.name.endswith(".tmp")
        ):
            continue
        pattern = WHEEL_NAME if path.name.endswith((".whl", ".whl.sha256")) else ARCHIVE_NAME
        if not pattern.match(path.name):
            problems.append(("N6", str(path.relative_to(ROOT))))
            continue
        if path.suffix != ".zip":
            continue
        slug = re.sub(r"^beatwright-", "", path.name)
        slug = re.sub(r"-\d+\.\d+\.\d+\.zip$", "", slug)
        with zipfile.ZipFile(path) as archive:
            roots = {name.split("/")[0] for name in archive.namelist()}
        if roots != {slug}:
            problems.append(("N6", str(path.relative_to(ROOT))))
    return problems


def check_titles(paths: list[str]) -> list[tuple[str, str]]:
    """Apply N7 and N8 to Markdown documents."""
    problems: list[tuple[str, str]] = []
    tracked_files = set(paths)
    for path in paths:
        if not path.endswith(".md") or path.startswith("vendor/"):
            continue
        text = (ROOT / path).read_text(encoding="utf-8")
        if path.startswith("docs/") and "/" not in path[5:]:
            heading = next(
                (line[2:].strip() for line in text.splitlines() if line.startswith("# ")), ""
            )
            if TITLES.get(path) != heading:
                problems.append(("N7", path))
        in_fence = False
        for line in text.splitlines():
            if FENCE.match(line):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            for target in LINK.findall(line):
                if target.startswith("#") or re.match(r"^[a-z]+:", target):
                    continue
                relative = target.split("#", 1)[0]
                if not relative:
                    continue
                resolved = (ROOT / path).parent / relative
                try:
                    resolved = resolved.resolve()
                    resolved.relative_to(ROOT)
                except OSError, ValueError:
                    problems.append(("N8", path))
                    continue
                if resolved.is_dir():
                    continue
                if not resolved.is_file() or str(resolved.relative_to(ROOT)) not in tracked_files:
                    problems.append(("N8", path))
    return problems


def check_ignored_tracking() -> list[tuple[str, str]]:
    """Apply N9 by checking for tracked files that also match ignore rules."""
    raw = subprocess.check_output(["git", "ls-files", "-ci", "--exclude-standard"], cwd=ROOT)
    return [("N9", path) for path in raw.decode().splitlines() if path]


def check_crates() -> list[tuple[str, str]]:
    """Apply N10 by comparing each crate directory name with its package name."""
    raw = subprocess.check_output(
        ["cargo", "metadata", "--no-deps", "--offline", "--format-version", "1"], cwd=ROOT
    )
    problems: list[tuple[str, str]] = []
    for package in json.loads(raw)["packages"]:
        manifest = Path(package["manifest_path"]).resolve()
        try:
            relative = manifest.parent.relative_to(ROOT)
        except ValueError:
            continue
        if relative.parts[:1] != ("crates",):
            continue
        if package["name"] != relative.name:
            problems.append(("N10", str(relative)))
    return problems


def main() -> int:
    """Report naming problems and fail when one is outside the baseline."""
    paths = tracked()
    problems = [
        *check_paths(paths),
        *check_artifacts(),
        *check_titles(paths),
        *check_ignored_tracking(),
        *check_crates(),
    ]
    exceptions = baseline()
    found = set(problems)
    stale = sorted(exceptions - found)
    unexpected = sorted(found - exceptions)
    for rule, path in unexpected:
        print(f"{rule} {path}")
    for rule, path in stale:
        print(f"stale baseline entry: {rule} {path}")
    return 1 if unexpected or stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
