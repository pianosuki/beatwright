"""Check package imports against the dependency baseline.

`docs/architecture/overview.md` describes the intended layering. A new import edge
between packages fails the check. When an edge disappears, remove its entry
from `tools/imports-baseline.txt`.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "beatwright"
BASELINE = ROOT / "tools" / "imports-baseline.txt"
PREFIX = "beatwright."
SERVER_ONLY = frozenset({"model", "compiler", "runtime", "render", "imports", "targets"})
PREVIEW = "preview"


class Edge(NamedTuple):
    """One package importing another."""

    source: str
    target: str

    def line(self: Edge) -> str:
        """Render the edge for the baseline file."""
        return f"{self.source} -> {self.target}"


def package_of(path: Path) -> str:
    """Return the package name that owns a module file."""
    parts = path.relative_to(PACKAGE).parts
    return parts[0] if len(parts) > 1 else "<root>"


def imported_packages(tree: ast.AST) -> set[str]:
    """Return the `beatwright` packages a module imports."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module.startswith(PREFIX):
                names.add(node.module[len(PREFIX) :].split(".")[0])
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(PREFIX):
                    names.add(alias.name[len(PREFIX) :].split(".")[0])
    return names


def actual_edges() -> set[Edge]:
    """Collect package-level import edges from the shipped source."""
    edges: set[Edge] = set()
    for path in PACKAGE.rglob("*.py"):
        if "engine" in path.relative_to(PACKAGE).parts:
            continue
        source = package_of(path)
        for target in imported_packages(ast.parse(path.read_bytes())):
            if target != source:
                edges.add(Edge(source, target))
    return edges


def baseline_edges() -> set[Edge]:
    """Read the recorded edges."""
    edges: set[Edge] = set()
    for line in BASELINE.read_text().splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        source, _, target = text.partition(" -> ")
        edges.add(Edge(source.strip(), target.strip()))
    return edges


def cycles(edges: set[Edge]) -> list[tuple[str, ...]]:
    """Return the strongly connected components with more than one package."""
    graph: dict[str, set[str]] = {}
    for edge in edges:
        graph.setdefault(edge.source, set()).add(edge.target)
        graph.setdefault(edge.target, set())
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    found: list[tuple[str, ...]] = []
    counter = 0

    def visit(node: str) -> None:
        nonlocal counter
        index[node] = low[node] = counter
        counter += 1
        stack.append(node)
        on_stack.add(node)
        for neighbour in graph[node]:
            if neighbour not in index:
                visit(neighbour)
                low[node] = min(low[node], low[neighbour])
            elif neighbour in on_stack:
                low[node] = min(low[node], index[neighbour])
        if low[node] == index[node]:
            component: list[str] = []
            while True:
                member = stack.pop()
                on_stack.discard(member)
                component.append(member)
                if member == node:
                    break
            if len(component) > 1:
                found.append(tuple(sorted(component)))

    for node in sorted(graph):
        if node not in index:
            visit(node)
    return sorted(found)


def main() -> int:
    """Compare the import graph with the baseline."""
    actual = actual_edges()
    baseline = baseline_edges()
    problems: list[str] = []
    for edge in sorted(actual - baseline):
        problems.append(f"new dependency edge: {edge.line()}")
    for edge in sorted(baseline - actual):
        problems.append(f"baseline edge no longer present; remove it: {edge.line()}")
    for edge in sorted(actual | baseline):
        if edge.source in SERVER_ONLY and edge.target == PREVIEW:
            problems.append(f"server package imported by core code: {edge.line()}")
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print(f"{len(problems)} dependency problem(s)", file=sys.stderr)
        return 1
    groups = cycles(actual)
    summary = ", ".join("+".join(group) for group in groups) or "none"
    print(f"imports: {len(actual)} package edges; cycle groups: {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
