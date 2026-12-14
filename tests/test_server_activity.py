"""Drain owned work even when gathering completed tasks never yields."""

from __future__ import annotations

import asyncio
import threading

import pytest
from pytest import MonkeyPatch

from beatwright.preview.activity import ProjectActivity


def test_drain_consumes_finished_batch_without_waiting_for_callbacks(
    monkeypatch: MonkeyPatch,
) -> None:
    async def scenario() -> None:
        activity = ProjectActivity()
        task = asyncio.create_task(asyncio.sleep(0))
        await task
        # Model the interval before the completion callback removes this task.
        activity.tasks.add(task)
        calls = 0

        async def immediate_gather(
            *tasks: asyncio.Future[object], return_exceptions: bool
        ) -> list[None]:
            nonlocal calls
            calls += 1
            assert calls == 1, "drain spun instead of consuming completed work"
            assert return_exceptions and all(item.done() for item in tasks)
            return [item.result() for item in tasks]

        monkeypatch.setattr(asyncio, "gather", immediate_gather)
        await activity.drain()
        assert not activity.busy()

    asyncio.run(scenario())


def test_cancelled_drain_preserves_running_work_and_a_later_join() -> None:
    async def scenario() -> None:
        activity = ProjectActivity()
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()

        def work() -> str:
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(5)
            return "finished"

        caller = asyncio.create_task(activity.threaded(work))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            for _ in range(2):
                drain = asyncio.create_task(activity.drain())
                await asyncio.sleep(0)
                drain.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await drain
                assert activity.busy() and activity.tasks
                assert not caller.done()
            joining = asyncio.create_task(activity.drain())
            await asyncio.sleep(0)
            assert not joining.done()
            release.set()
            await asyncio.wait_for(joining, 2)
            assert await caller == "finished"
            assert not activity.busy()
        finally:
            release.set()
            await asyncio.gather(caller, return_exceptions=True)

    asyncio.run(scenario())


def test_cancelled_drain_keeps_queued_thread_work_joinable() -> None:
    from concurrent.futures import ThreadPoolExecutor

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        occupied = asyncio.Event()
        release = threading.Event()
        activity = ProjectActivity()

        def occupy() -> None:
            loop.call_soon_threadsafe(occupied.set)
            assert release.wait(5)

        blocker = loop.run_in_executor(None, occupy)
        caller = None
        try:
            await asyncio.wait_for(occupied.wait(), 2)
            caller = asyncio.create_task(activity.threaded(lambda: "queued result"))
            await asyncio.sleep(0)
            assert activity.tasks and activity.operations == 0 and activity.busy()
            drain = asyncio.create_task(activity.drain())
            await asyncio.sleep(0)
            drain.cancel()
            with pytest.raises(asyncio.CancelledError):
                await drain
            assert activity.tasks and not caller.done()
            release.set()
            assert await asyncio.wait_for(caller, 2) == "queued result"
            await activity.drain()
            assert not activity.busy()
        finally:
            release.set()
            await blocker
            if caller is not None:
                await asyncio.gather(caller, return_exceptions=True)

    asyncio.run(scenario())


def test_drain_preserves_newly_admitted_work_and_reports_worker_exceptions() -> None:
    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        activity = ProjectActivity()
        entered = [asyncio.Event(), asyncio.Event()]
        release = [threading.Event(), threading.Event()]

        def work(index: int) -> str:
            loop.call_soon_threadsafe(entered[index].set)
            assert release[index].wait(5)
            if index:
                raise ValueError("worker failed")
            return "ok"

        callers = [asyncio.create_task(activity.threaded(work, 0))]
        try:
            await asyncio.wait_for(entered[0].wait(), 2)
            drain = asyncio.create_task(activity.drain())
            await asyncio.sleep(0)
            callers.append(asyncio.create_task(activity.threaded(work, 1)))
            await asyncio.wait_for(entered[1].wait(), 2)
            release[0].set()
            assert await callers[0] == "ok"
            await asyncio.sleep(0)
            assert not drain.done()
            release[1].set()
            await asyncio.wait_for(drain, 2)
            with pytest.raises(ValueError, match="worker failed"):
                await callers[1]
            assert not activity.busy()
        finally:
            for gate in release:
                gate.set()
            await asyncio.gather(*callers, return_exceptions=True)

    asyncio.run(scenario())
