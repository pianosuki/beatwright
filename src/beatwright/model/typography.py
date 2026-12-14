"""Shaping options shared by authoring validation and text layout."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TypedDict


class _TextOptions(TypedDict):
    """The two shaping options Pillow accepts on every text draw and measure."""

    direction: str | None
    language: str | None


def text_options(
    direction: str = "auto",
    language: str | None = None,
    fallback_fonts: Sequence[str] = (),
) -> _TextOptions:
    """Validate font selection and map automatic direction to the shaper default."""
    if not isinstance(direction, str) or direction not in {"auto", "ltr", "rtl"}:
        raise ValueError("Text direction must be auto, ltr or rtl")
    if language is not None and (
        not isinstance(language, str)
        or len(language) > 63
        or not re.fullmatch(r"[A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8})*", language)
    ):
        raise ValueError("Text language needs a BCP 47 tag, such as ar, he or sr-Latn")
    if not isinstance(fallback_fonts, (list, tuple)) or len(fallback_fonts) > 8:
        raise ValueError("Choose at most eight fallback font references")
    if any(
        not isinstance(ref, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", ref)
        for ref in fallback_fonts
    ):
        raise ValueError("Fallback fonts need sha256 references")
    if len(set(fallback_fonts)) != len(fallback_fonts):
        raise ValueError("Fallback font references must be unique")
    return {"direction": None if direction == "auto" else direction, "language": language}
