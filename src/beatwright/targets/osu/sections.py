"""Storyboard section markers shared by the scene and timeline writers.

The client rejects a storyboard whose last line is a transformation command, so
both writers close the file with the trailing layer markers.
"""

from __future__ import annotations

HEADER = (
    "[Events]",
    "//Background and Video events",
    "//Storyboard Layer 0 (Background)",
    "//Storyboard Layer 1 (Fail)",
    "//Storyboard Layer 2 (Pass)",
    "//Storyboard Layer 3 (Foreground)",
)
TAIL = (
    "//Storyboard Layer 4 (Overlay)",
    "//Storyboard Sound Samples",
)


def require_closing(text: str) -> None:
    """Reject a storyboard whose last line is a command, which the client refuses."""
    last = next((line for line in reversed(text.splitlines()) if line.strip()), "")
    if not last.startswith("//"):
        raise ValueError("Storyboard must end with a layer marker comment")
