"""Portable relative path components shared by project data and snapshots."""

from __future__ import annotations

_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_SUPERSCRIPT_DEVICES = {"COM¹", "COM²", "COM³", "LPT¹", "LPT²", "LPT³"}


def parts(name: str) -> tuple[str, ...]:
    """Return validated portable components of a relative path."""
    if not isinstance(name, str) or not name:
        raise ValueError(f"Snapshot path must be a nonempty relative string (got {name!r})")
    components = tuple(name.split("/"))
    for component in components:
        if not component or component in {".", ".."} or component.endswith((".", " ")):
            raise ValueError(f"Snapshot path {name!r} must use portable relative components")
        if any(ord(char) < 32 or char in '<>:"\\|?*' for char in component):
            raise ValueError(f"Snapshot path {name!r} has a nonportable character")
        stem = component.split(".", 1)[0].upper()
        if stem in _RESERVED or stem in _SUPERSCRIPT_DEVICES:
            raise ValueError(f"Snapshot path {name!r} uses a reserved device name")
    return components
