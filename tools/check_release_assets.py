"""Verify the input digests for The Empress and Edge of the World.

The Empress release attaches only reviewed inputs. They include the owner's
artwork, the OFL fonts and the timing and presentation tables. This check
verifies those files. The prepare script uses them to regenerate every
derived texture and the compiled timeline.

The soundtrack is not shipped. Its digest is pinned in the manifest and checked
by the prepare script against the user's original `.osz`.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "the-empress"
MANIFEST = EXAMPLE / "inputs.json"
EDGE = ROOT / "examples" / "edge-of-the-world"
EDGE_INPUTS = (
    "film/dust.png",
    "film/signature.png",
    "film/signature-3x.png",
    "submitted-profile.json",
    "storyboard/reference.json",
)
ROOTS = ("artwork", "template/fonts", "template/data")


def digest(path: Path) -> str:
    """Hash a file without loading it into memory."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main() -> int:
    """Check every pinned input and reject unpinned files under the input roots."""
    manifest: dict[str, Any] = json.loads(MANIFEST.read_text(encoding="utf-8"))
    files: dict[str, str] = dict(manifest["files"])
    problems: list[str] = []
    for relative, expected in sorted(files.items()):
        path = EXAMPLE / relative
        if (
            not any(path.is_relative_to(EXAMPLE / root) for root in ROOTS)
            or path.resolve() != path
            or not path.is_file()
        ):
            problems.append(f"missing input: {relative}")
            continue
        actual = digest(path)
        if actual != expected:
            problems.append(f"{relative}: sha256 {actual} != {expected}")
    present = {
        str(path.relative_to(EXAMPLE))
        for root in ROOTS
        for path in (EXAMPLE / root).rglob("*")
        if path.is_file()
    }
    for relative in sorted(present - set(files)):
        problems.append(f"unpinned input: {relative}")
    audio = manifest["audio"]
    for key in ("filename", "bytes", "sha256"):
        if key not in audio:
            problems.append(f"audio: missing {key}")
    edge = json.loads((EDGE / "inputs.json").read_text(encoding="utf-8"))
    if set(edge["files"]) != set(EDGE_INPUTS):
        problems.append("Edge of the World input list changed")
    for name in EDGE_INPUTS:
        file = EDGE / name
        if not file.is_file() or file.resolve() != file or digest(file) != edge["files"].get(name):
            problems.append(f"missing or altered input in Edge of the World: {name}")
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 1
    print(
        f"release assets: {len(files) + len(EDGE_INPUTS)} example inputs match their pinned digests"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
