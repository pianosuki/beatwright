"""Track project work even when an HTTP client disconnects."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Self


class ProjectActivity:
    """Keep a project busy until its owned work has finished."""

    def __init__(self: Self) -> None:
        self.lock = threading.Lock()
        self.operations = 0
        self.tasks: set[asyncio.Task[object]] = set()

    @contextmanager
    def working(self: Self) -> Iterator[None]:
        """Count a synchronous operation for the lifetime of the context."""
        with self.lock:
            self.operations += 1
        try:
            yield
        finally:
            with self.lock:
                self.operations -= 1

    def busy(self: Self) -> bool:
        """Report whether any operation or owned task is still active."""
        with self.lock:
            return bool(self.operations or self.tasks)

    async def threaded[T, *Args](self: Self, fn: Callable[[*Args], T], *args: *Args) -> T:
        """Run work off the event loop and keep it alive after request cancellation."""

        # Shield the owned task from request cancellation. Otherwise a disconnected client can
        # make a running task look idle to the workspace reaper.
        def work() -> T:
            with self.working():
                return fn(*args)

        task = asyncio.create_task(asyncio.to_thread(work))
        self.tasks.add(task)

        def complete(finished: asyncio.Task[object]) -> None:
            self.tasks.discard(finished)
            if not finished.cancelled():
                finished.exception()

        task.add_done_callback(complete)
        return await asyncio.shield(task)

    async def drain(self: Self) -> None:
        """Wait for owned tasks after the caller has stopped accepting work.

        Cancelling the wait leaves the tasks running for a later drain.
        """
        while self.tasks:
            batch = tuple(self.tasks)
            await asyncio.shield(asyncio.gather(*batch, return_exceptions=True))
            # Gathering completed tasks need not yield to their queued callbacks.
            # Consume this batch ourselves so shutdown cannot starve the loop.
            self.tasks.difference_update(task for task in batch if task.done())
