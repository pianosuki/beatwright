"""Generate reference pages and resolve repository links for MkDocs.

The wheel's reference pages use absolute GitHub links for files the wheel
does not ship. Make those links site-relative when they point into ``docs/``.
Links outside ``docs/`` point to the repository.
"""

from __future__ import annotations

import posixpath
import re
import subprocess
import sys
from pathlib import Path
from typing import Protocol

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "https://github.com/pianosuki/beatwright/blob/main/"
BLOB = re.compile(r"https://github\.com/pianosuki/beatwright/blob/main/(docs/[^)\s#]+)(#[^)\s]*)?")
LINK = re.compile(r"\]\(([^)\s#]+)(#[^)\s]*)?\)")


class _PageFile(Protocol):
    src_path: str


class _Page(Protocol):
    file: _PageFile


def on_startup(*, command: str, **_: object) -> None:
    """Regenerate the reference pages before MkDocs reads the sources."""
    if command in {"build", "serve"}:
        subprocess.run([sys.executable, "tools/build_docs.py"], cwd=ROOT, check=True)


def on_page_markdown(markdown: str, *, page: _Page, **_: object) -> str:
    """Rewrite repository links into links the site can resolve."""
    source = Path(page.file.src_path).parent.as_posix()
    markdown = BLOB.sub(
        lambda match: (
            posixpath.relpath(match.group(1).removeprefix("docs/"), source) + (match.group(2) or "")
        ),
        markdown,
    )

    def repository_link(match: re.Match[str]) -> str:
        target = match.group(1)
        anchor = match.group(2) or ""
        if target.startswith(("http://", "https://", "mailto:", "#", "/")):
            return match.group(0)
        resolved = posixpath.normpath(posixpath.join(source, target))
        if resolved.startswith(".."):
            repository = posixpath.normpath(posixpath.join("docs", resolved))
            return f"]({REPOSITORY}{repository}{anchor})"
        return match.group(0)

    return LINK.sub(repository_link, markdown)
