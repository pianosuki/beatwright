"""Derive and validate the osu! storyboard filename stem."""

from __future__ import annotations

from beatwright.model import JsonObject

DEFAULT_STEM = "beatwright"


def osb_stem(project: JsonObject) -> str:
    """Return the filename stem osu! resolves for this project."""
    source = project.get("source")
    if isinstance(source, dict) and source.get("adapter") == "osu":
        artist = str(source.get("artist") or "").strip()
        title = str(source.get("title") or "").strip()
        creator = str(source.get("creator") or "").strip()
        if artist and title:
            return f"{artist} - {title}" + (f" ({creator})" if creator else "")
    return DEFAULT_STEM


def validate_stem(name: str) -> str:
    """Reject a stem that is not a single filename."""
    if (
        not name
        or len(name) > 200
        or name in {".", ".."}
        or any(character in name for character in "/\\\0")
    ):
        raise ValueError("Storyboard name must be one filename without path separators")
    return name
