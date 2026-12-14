"""PNG admission limits shared by asset import and rendering."""

import os

MAX_PNG_BYTES = 16 * 1024 * 1024
MAX_PNG_PIXELS = 4 * 1024 * 1024

ARTWORK_PIXELS = 64 * 1024 * 1024
ARTWORK_BYTES = 64 * 1024 * 1024
MAX_ARTWORK_LIMIT = 1024 * 1024 * 1024


def artwork_limits() -> tuple[int, int]:
    """The operator can raise the decoded-artwork budget for a known production.

    The advisory defaults are 64 Mi-pixels and 64 MiB of encoded artwork. Verification warns
    when a timeline exceeds these limits and still publishes it. Set BEATWRIGHT_ARTWORK_PIXELS /
    BEATWRIGHT_ARTWORK_BYTES to adjust the thresholds. Values are capped at 1 Gi.
    """

    def read(name: str, default: int) -> int:
        raw = os.environ.get(name)
        if raw is None:
            return default
        try:
            value = int(raw)
        except ValueError as error:
            raise ValueError(f"{name} must be an integer") from error
        if not 0 < value <= MAX_ARTWORK_LIMIT:
            raise ValueError(f"{name} must be in 1..{MAX_ARTWORK_LIMIT}")
        return value

    return read("BEATWRIGHT_ARTWORK_PIXELS", ARTWORK_PIXELS), read(
        "BEATWRIGHT_ARTWORK_BYTES", ARTWORK_BYTES
    )
