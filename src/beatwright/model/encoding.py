"""Canonical compact JSON encoding for capture identities."""

from __future__ import annotations

import json


def encoded(value: object) -> bytes:
    """Encode compact, key-sorted JSON in UTF-8 for capture identities."""
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
