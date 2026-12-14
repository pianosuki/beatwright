"""Check that the documentation links resolve and every page is reachable."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:")
BLOB = re.compile(r"^https://github\.com/pianosuki/beatwright/blob/main/([^#)]+)(?:#(.*))?$")
FENCE = re.compile(r"^```")


def markdown_files() -> list[Path]:
    """List tracked Markdown files, including the root policy files."""
    files = [
        ROOT / name
        for name in (
            "README.md",
            "AGENTS.md",
            "CONTRIBUTING.md",
            "SECURITY.md",
            "CHANGELOG.md",
            "THIRD-PARTY-NOTICES.md",
        )
    ]
    files += sorted((ROOT / "docs").rglob("*.md"))
    files += sorted((ROOT / "examples").rglob("*.md"))
    return [path for path in files if path.is_file()]


def headings(path: Path) -> list[str]:
    """Read headings outside fenced code blocks."""
    found = []
    in_fence = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = HEADING.match(line)
        if match:
            found.append(match.group(2))
    return found


def slug(text: str) -> str:
    """Convert a heading to its GitHub anchor."""
    lowered = text.strip().lower()
    stripped = re.sub(r"[^\w\s-]", "", lowered, flags=re.UNICODE)
    return re.sub(r"\s+", "-", stripped)


def anchors(path: Path) -> set[str]:
    """Every anchor one file defines."""
    return {slug(text) for text in headings(path)}


def links(path: Path) -> list[str]:
    """Link targets outside fenced code blocks."""
    found = []
    in_fence = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if FENCE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence:
            found.extend(LINK.findall(line))
    return found


def resolve(source: Path, target: str) -> tuple[Path | None, str]:
    """Split a relative link into its path and anchor."""
    path, _, anchor = target.partition("#")
    if not path:
        return source, anchor
    return (source.parent / path).resolve(), anchor


def check() -> list[str]:
    """Return every broken link and every unreachable page."""
    problems: list[str] = []
    pages = markdown_files()
    inbound: dict[Path, int] = dict.fromkeys(pages, 0)
    for page in pages:
        for target in links(page):
            blob = BLOB.match(target)
            if blob:
                resolved = (ROOT / blob.group(1)).resolve()
                anchor = blob.group(2) or ""
                if not resolved.is_file():
                    problems.append(f"{page.relative_to(ROOT)}: missing {target}")
                elif anchor and anchor not in anchors(resolved):
                    problems.append(f"{page.relative_to(ROOT)}: no anchor #{anchor} in {target}")
                continue
            if SCHEME.match(target):
                continue
            resolved, anchor = resolve(page, target)
            if resolved is None:
                continue
            relative = page.relative_to(ROOT)
            if not resolved.exists():
                problems.append(f"{relative}: missing {target}")
                continue
            if resolved.is_dir():
                index = next(
                    (
                        resolved / name
                        for name in ("index.md", "README.md")
                        if (resolved / name).is_file()
                    ),
                    None,
                )
                if index is not None:
                    inbound[index] = inbound.get(index, 0) + 1
                else:
                    for child in resolved.glob("*.md"):
                        inbound[child] = inbound.get(child, 0) + 1
                continue
            if resolved.suffix == ".md":
                inbound[resolved] = inbound.get(resolved, 0) + 1
                if anchor and anchor not in anchors(resolved):
                    problems.append(f"{relative}: no anchor #{anchor} in {target}")
    entry = {
        ROOT / name
        for name in (
            "README.md",
            "AGENTS.md",
            "CONTRIBUTING.md",
            "SECURITY.md",
            "CHANGELOG.md",
            "THIRD-PARTY-NOTICES.md",
        )
    }
    for page, count in sorted(inbound.items()):
        if page not in entry and count == 0:
            problems.append(f"{page.relative_to(ROOT)}: not linked from another page")
    return problems


def main() -> int:
    """Print each problem and fail when any exists."""
    problems = check()
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 1
    print(f"documentation links: {len(markdown_files())} pages checked")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
