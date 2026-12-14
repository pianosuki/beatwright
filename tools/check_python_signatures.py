"""Check method receiver annotations, which Ruff skips."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path


def _missing(path: Path) -> Iterator[tuple[int, str]]:
    tree = ast.parse(path.read_bytes(), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for method in node.body:
                if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                positional = [*method.args.posonlyargs, *method.args.args]
                if positional:
                    receiver = positional[0]
                    if receiver.arg in {"self", "cls"} and receiver.annotation is None:
                        yield receiver.lineno, f"{method.name} needs a type for {receiver.arg}"


def main() -> int:
    """Report unannotated method receivers in the checkout."""
    files = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", "*.py"]
    )
    failed = False
    for name in filter(None, files.split(b"\0")):
        path = Path(os.fsdecode(name))
        if path.is_file():
            for line, message in _missing(path):
                print(f"{path}:{line}: {message}", file=sys.stderr)
                failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
