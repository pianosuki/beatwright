"""Read source labels indexed by storyboard declaration order."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .brief import read_document

if TYPE_CHECKING:
    from pathlib import Path

MAX_SPRITES = 262_144
_MAX_LABEL_LENGTH = 128
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _validate_label(value: object) -> str | None:
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= _MAX_LABEL_LENGTH
        or value.strip() != value
        or not value.isprintable()
    ):
        raise ValueError("Use a printable sprite label of 1 to 128 characters without outer spaces")
    return value


def read_labels(path: Path, sha256: str, sprites: int) -> tuple[str | None, ...]:
    """Read version 1 labels bound to an expected storyboard digest and count."""
    if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
        raise ValueError("Expected a lowercase storyboard SHA-256 digest")
    if type(sprites) is not int or not 0 <= sprites <= MAX_SPRITES:
        raise ValueError(f"Expected a sprite count between 0 and {MAX_SPRITES}")
    # A supplementary character can occupy two six-byte JSON escapes.
    maximum = 1024 + sprites * (12 * _MAX_LABEL_LENGTH + 8)
    document = read_document(path, maximum)
    if not isinstance(document, dict) or document.keys() != {
        "version",
        "storyboard_sha256",
        "labels",
    }:
        raise ValueError("Expected version, storyboard_sha256 and labels fields")
    if type(document["version"]) is not int or document["version"] != 1:
        raise ValueError("Unsupported sprite labels version")
    if document["storyboard_sha256"] != sha256:
        raise ValueError("Sprite labels storyboard SHA-256 does not match")
    labels: object = document["labels"]
    if not isinstance(labels, list) or len(labels) != sprites:
        raise ValueError("Expected one label per storyboard declaration")
    return tuple(_validate_label(value) for value in labels)
