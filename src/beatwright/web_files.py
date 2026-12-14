"""Browser files used by both servers, the engine loader, wheel builds and tests.

The TypeScript configs, Makefile and ``.gitignore`` list the JavaScript files
built from ``web/`` for ``preview/web`` and ``lyrics/web``. The browser list must
match this one. See ``tests/test_web_files.py``.

The servers read ``SHARED_SCRIPTS`` from the verified engine bundle so the
browser runs the exact bytes the engine hashed.
"""

from __future__ import annotations

from pathlib import Path

# Assets both pages load, served from the shared directory next to this module.
SHARED_ROOT = Path(__file__).resolve().parent / "web"

SHARED_SCRIPTS: tuple[str, ...] = (
    "preview.js",
    "shared-scene.js",
    "owned-client.mjs",
    "owned-worker.mjs",
)

PREVIEW_PAGES: tuple[str, ...] = (
    "preview.html",
    "preview.css",
    "tokens.css",
    "grid.css",
    "transport.css",
    "app-header.css",
    "grid.js",
    "input.js",
    "transport.js",
    "playback.js",
)

# The wheel requires all outputs of ``npm run build``.
GENERATED_SCRIPTS: tuple[str, ...] = (
    "preview/web/preview.js",
    "preview/web/grid.js",
    "preview/web/input.js",
    "preview/web/transport.js",
    "preview/web/playback.js",
    "preview/web/owned-worker.mjs",
    "lyrics/web/grid.js",
    "lyrics/web/input.js",
    "lyrics/web/transport.js",
    "lyrics/web/lyrics.js",
    "lyrics/web/lyrics-dom.js",
    "lyrics/web/lyrics-retime.js",
    "lyrics/web/lyrics-align.js",
    "lyrics/web/lyrics-insert.js",
    "lyrics/web/lyrics-tracks.js",
)

LYRICS_PAGES: tuple[str, ...] = (
    "lyrics.html",
    "lyrics.css",
    "tokens.css",
    "grid.css",
    "transport.css",
    "app-header.css",
    "grid.js",
    "input.js",
    "transport.js",
    "lyrics.js",
    "lyrics-dom.js",
    "lyrics-retime.js",
    "lyrics-align.js",
    "lyrics-insert.js",
    "lyrics-tracks.js",
)


def generated_assets() -> tuple[Path, ...]:
    """Every compiled asset the wheel needs, as an absolute path."""
    root = Path(__file__).resolve().parent
    return tuple(root / name for name in GENERATED_SCRIPTS)


def preview_files() -> frozenset[str]:
    """Every file the preview server may serve."""
    return frozenset(SHARED_SCRIPTS) | frozenset(PREVIEW_PAGES)


def lyrics_files() -> frozenset[str]:
    """Every file the lyric editor server may serve."""
    return frozenset(LYRICS_PAGES)
