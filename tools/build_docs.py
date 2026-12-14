"""Generate the CLI, authoring and Python build references."""

from __future__ import annotations

import argparse
import enum
import inspect
import re
from pathlib import Path
from typing import TypeAliasType

import mdformat

ROOT = Path(__file__).resolve().parents[1]
WRAP = 80

COMMON_FLAGS = {"--json", "-q", "--quiet", "-v", "--verbose", "--no-progress"}


def default_text(action: argparse.Action) -> str:
    """Render one option default the way a reader can type it."""
    value = action.default
    if value is argparse.SUPPRESS or value is None or value == "":
        return ""
    if isinstance(value, bool):
        return "false" if not value else "true"
    return f"`{value}`"


def option_rows(parser: argparse.ArgumentParser, *, include_common: bool = False) -> list[str]:
    """Render the options a reader can pass, one table row each."""
    rows = []
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            continue
        if action.help is argparse.SUPPRESS:
            continue
        flags = [flag for flag in action.option_strings if flag not in {"-h", "--help"}]
        if not flags or (set(flags) <= COMMON_FLAGS and not include_common):
            continue
        name = ", ".join(f"`{flag}`" for flag in flags)
        help_text = " ".join((action.help or "").split())
        rows.append(f"| {name} | {default_text(action)} | {help_text} |")
    return rows


def command_section(parser: argparse.ArgumentParser, path: str) -> list[str]:
    """Render one command's purpose, usage and options."""
    lines = [f"## `{path}`", ""]
    description = " ".join((parser.description or "").split())
    if description:
        lines += [description.rstrip(".") + ".", ""]
    if parser.epilog:
        lines += [parser.epilog, ""]
    prog, parser.prog = parser.prog, path
    usage = parser.format_usage().strip()
    parser.prog = prog
    lines += ["```text", usage, "```", ""]
    rows = option_rows(parser)
    if rows:
        lines += ["| Option | Default | Description |", "| --- | --- | --- |"]
        lines += [*rows, ""]
    return lines


def nested_commands(parser: argparse.ArgumentParser) -> list[tuple[str, argparse.ArgumentParser]]:
    """List the subcommands of a parser that has its own subparsers."""
    found = []
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            found.extend(sorted(action.choices.items()))
    return found


def cli_page() -> str:
    """Build the CLI reference from the argument parser."""
    from beatwright.cli import GROUPS, VISIBLE, build_parser

    parser = build_parser()
    flat = {
        name: child
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
        for name, child in action.choices.items()
    }
    sub = next(
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    )
    lines = [
        "# CLI reference",
        "",
        "Run `beatwright --list` for subcommands or `beatwright COMMAND --help` for flags.",
        "Every command accepts `--json`, `-q`/`--quiet`, `-v`/`--verbose` and",
        "`--no-progress`. See [Global options](#global-options) for details.",
        "Put `--color` before the command to control diagnostic colors.",
        "",
        "## Commands",
        "",
        "| Command | Purpose |",
        "| --- | --- |",
    ]
    for name, child in sorted(sub.choices.items()):
        if name not in VISIBLE:
            continue
        purpose = " ".join((child.description or "").split())
        lines.append(f"| [`{name}`](#beatwright-{name}) | {purpose} |")
    lines += ["", "## Global options", ""]
    rows = option_rows(parser, include_common=True)
    if rows:
        lines += ["| Option | Default | Description |", "| --- | --- | --- |"]
        lines += [*rows, ""]
    for name, child in sorted(sub.choices.items()):
        if name not in VISIBLE:
            continue
        lines += command_section(child, f"beatwright {name}")
        children = GROUPS.get(name, {})
        for nested, grandchild in nested_commands(child):
            target = flat.get(children.get(nested, ""), grandchild)
            lines += command_section(target, f"beatwright {name} {nested}")
    return "\n".join(lines).rstrip() + "\n"


def signature_text(name: str, value: object) -> str:
    """Render a callable signature, or a constant assignment."""
    if isinstance(value, enum.EnumType):
        return "\n".join(f"{name}.{member}" for member in value.__members__)
    if inspect.isclass(value) or inspect.isfunction(value) or inspect.ismethod(value):
        try:
            signature = inspect.signature(value).format(
                max_width=75 - len(name), quote_annotation_strings=False
            )
        except TypeError, ValueError:
            signature = ""
        if signature and signature != "(*args, **kwargs)":
            return f"{name}{signature}"
        return f"{name}"
    if isinstance(value, TypeAliasType):
        value = value.__value__
    annotation = re.sub(r"\bbeatwright\.(?:\w+\.)+", "", repr(value))
    return f"{name} = {annotation}"


def author_page() -> str:
    """Build the authoring reference from the package exports."""
    from beatwright import author

    lines = [
        "# Authoring API",
        "",
        "Import these names from `beatwright.author`. For examples of motion and timing,",
        "see [Authoring](../guides/authoring.md). To export a project, use the",
        "[Python build API](build-api.md).",
        "",
    ]
    for name in author.__all__:
        value = getattr(author, name)
        lines += [f"## `{name}`", "", "```python", signature_text(name, value), "```", ""]
        documented = inspect.isclass(value) or inspect.isfunction(value) or inspect.ismethod(value)
        doc = inspect.getdoc(value) or "" if documented else ""
        summary = doc.split("\n\n")[0].strip()
        if summary:
            lines += [" ".join(summary.split()), ""]
    return "\n".join(lines).rstrip() + "\n"


def build_page() -> str:
    """Generate the public build signatures and the imports used by examples."""
    from importlib import import_module

    from check_example_api import EDGE_SPRITE, PUBLIC

    lines = [
        "# Python build API",
        "",
        "Start with [Build from Python](../guides/python-builds.md). "
        "The [authoring API](author-api.md) covers the objects you draw.",
        "",
        "Use the import paths below in scripts and extensions. Beatwright 1.x supports "
        "these names and their documented behavior. Receipts and frames can gain fields. "
        "Treat unlisted compiler, runtime and delivery helpers as internal.",
        "",
    ]
    for module_name in (
        "beatwright.project",
        "beatwright.project.assets",
        "beatwright.project.clock",
        "beatwright.alignment",
        "beatwright.imports.beatmap",
        "beatwright.build",
        "beatwright.frames",
    ):
        module = import_module(module_name)
        names = PUBLIC[module_name]
        if (
            module_name in ("beatwright.build", "beatwright.frames", "beatwright.alignment")
            and set(module.__all__) != names
        ):
            raise ValueError(f"Example imports and {module_name}.__all__ differ")
        lines += [f"## `{module_name}`", ""]
        for name in sorted(names):
            value = getattr(module, name)
            if inspect.isclass(value) and (
                issubclass(value, Exception) or hasattr(value, "__required_keys__")
            ):
                doc = inspect.getdoc(value) or ""
                lines += [f"- `{name}` " + doc.split("\n\n")[0], ""]
                continue
            signature = inspect.signature(value).format(
                max_width=75 - len(name), quote_annotation_strings=False
            )
            lines += ["```python", name + signature, "```", ""]
            doc = inspect.getdoc(value) or ""
            if doc:
                lines += [" ".join(doc.split("\n\n")[0].split()), ""]
        if module_name == "beatwright.alignment":
            lines += [
                "Use `status(language)` to check the local models without downloading. "
                "Call `prepare(language)` only after the user approves setup. "
                "For a cancellable job, pass `Task(progress=callback, cancel=event)`. "
                "The callback receives a short status message. Set the `threading.Event` to cancel.",
                "",
                "`align` returns a draft. Read `draft.summary()` for word and flag counts, "
                "or save `draft.document` as a private timing file. "
                "`draft.apply()` checks the revision and recording, then adds one track. "
                "Use `draft.apply(track_id=...)` to fill an existing empty track. "
                "See [Automatic timing](../guides/timing-lyrics.md#automatic-timing).",
                "",
            ]
        if module_name == "beatwright.frames":
            lines += [
                "Use `reader.sample(time_ms)` with an integer or `fractions.Fraction`. "
                "`reader.manifest_sha256` identifies the pinned timeline. "
                "A `with` block calls `reader.close()` on exit.",
                "",
            ]
    lines += [
        "## Other supported example imports",
        "",
        "The examples also use the [authoring API](author-api.md) and these modules.",
        "",
    ]
    for module_name, names in sorted(PUBLIC.items()):
        if module_name != "beatwright.imports.beatmap" and module_name.startswith(
            ("beatwright.author.", "beatwright.imports.")
        ):
            lines += [
                f"- From `{module_name}` import " + ", ".join(f"`{n}`" for n in sorted(names))
            ]
    lines += [
        "",
        "## Direct sprite output",
        "",
        "Use `export_osu` for most projects. Edge of the World uses a "
        "lower-level [sprite writer](../guides/direct-sprites.md) to fit the map's size budget. "
        "Only the names listed here have 1.x support in these modules.",
        "",
    ]
    for module_name, names in sorted(EDGE_SPRITE.items()):
        lines += [f"- From `{module_name}` import " + ", ".join(f"`{n}`" for n in sorted(names))]
    lines += [
        "",
        "## Rust extensions",
        "",
        "Return ordinary Python geometry or pass [packed line segments](../guides/projection.md#send-independent-lines-from-rust) "
        "to `WorldBatch.segments`. Engine symbols and Rust types can change between releases.",
        "",
    ]
    return "\n".join(lines)


PAGES = {
    "docs/reference/build-api.md": build_page,
    "docs/reference/cli.md": cli_page,
    "docs/reference/author-api.md": author_page,
}


def format_markdown(text: str) -> str:
    """Wrap the generated Markdown at the repository line width."""
    return mdformat.text(text, options={"wrap": WRAP}, extensions=["gfm"])


def main(argv: list[str] | None = None) -> int:
    """Write the generated pages, or check that they are current."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail when a page is stale")
    args = parser.parse_args(argv)
    stale = []
    for relative, build in PAGES.items():
        path = ROOT / relative
        text = format_markdown(build())
        if args.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                stale.append(relative)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    if stale:
        print("stale generated docs: " + ", ".join(stale))
        print("Run `make docs`.")
        return 1
    if not args.check:
        print(f"generated {len(PAGES)} pages")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
