"""Send ordered frames to one encoder. Never pickle a native object or an engine handle."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from functools import partial
from multiprocessing import get_context
from typing import TYPE_CHECKING

from .accent import exposure
from .shot import Film, movie_grid

if TYPE_CHECKING:
    from collections.abc import Generator


def _page_ms(width: int, fps: int) -> int:
    # Three UHD frames take about 36 MiB. Keep each worker message short
    # and align every boundary to a whole number of frames.
    if width >= 3840:
        return 50 if fps == 60 else 100
    return 200


def _render(
    start: int, *, film: Film, end: int, fps: int, width: int, rust: bool
) -> tuple[int, bytes]:
    stop = min(end, start + _page_ms(width, fps))
    if rust:
        film = film.accelerated()
    clip = film.page(start, stop, fps)
    pixels = b"".join(
        clip.render(at, width=width, exposure=exposure(at, bt709=film.uhd), format="yuv420p")
        for at in clip.times
    )
    return stop, pixels


def render_pages(
    film: Film, start: int, end: int, fps: int, width: int, *, workers: int, rust: bool
) -> Generator[tuple[int, bytes]]:
    """Render short pages in song order with at most four workers and a bounded queue."""
    movie_grid(start, end, fps)
    if not 1 <= workers <= 4:
        raise ValueError("Choose one to four movie workers")
    render = partial(_render, film=film, end=end, fps=fps, width=width, rust=rust)
    starts = range(start, end, _page_ms(width, fps))
    if workers == 1:
        yield from map(render, starts)
        return
    with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn")) as pool:
        yield from pool.map(render, starts, buffersize=workers)
