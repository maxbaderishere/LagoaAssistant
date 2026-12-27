"""Stopping work when the user stops the request."""

import asyncio

import pytest
from fastapi import Request
from starlette.types import Message

from app.core.cancellation import run_until_stopped, wait_for_disconnect
from app.core.exceptions import ClientClosedRequestError


class Hanging:
    """Work that never ends by itself.

    Attributes:
        started: Set once the work runs.
        cancelled: Whether it was cancelled.
    """

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = False

    async def run(self) -> None:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise


async def test_result_of_finished_work_is_returned() -> None:
    signal = Hanging()

    async def work() -> str:
        await signal.started.wait()
        return "done"

    assert await run_until_stopped(work(), signal.run) == "done"
    assert signal.cancelled


async def test_error_of_the_work_is_raised() -> None:
    signal = Hanging()

    async def work() -> None:
        await signal.started.wait()
        raise LookupError("broken")

    with pytest.raises(LookupError, match="broken"):
        await run_until_stopped(work(), signal.run)
    assert signal.cancelled


async def test_stop_cancels_the_work() -> None:
    work = Hanging()

    async def stopped() -> None:
        await work.started.wait()

    with pytest.raises(ClientClosedRequestError):
        await run_until_stopped(work.run(), stopped)
    assert work.cancelled


async def test_stop_waits_for_the_work_to_clean_up() -> None:
    started = asyncio.Event()
    cleaned = False

    async def work() -> None:
        nonlocal cleaned
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            cleaned = True

    async def stopped() -> None:
        await started.wait()

    with pytest.raises(ClientClosedRequestError):
        await run_until_stopped(work(), stopped)
    assert cleaned


async def test_cancelling_the_caller_cancels_both() -> None:
    work, signal = Hanging(), Hanging()
    caller = asyncio.create_task(run_until_stopped(work.run(), signal.run))
    await work.started.wait()
    await signal.started.wait()

    caller.cancel()

    with pytest.raises(asyncio.CancelledError):
        await caller
    assert work.cancelled
    assert signal.cancelled


async def test_only_a_disconnect_ends_the_wait() -> None:
    messages: list[Message] = [
        {"type": "http.request", "body": b"", "more_body": False},
        {"type": "http.disconnect"},
        {"type": "http.request"},
    ]

    async def receive() -> Message:
        return messages.pop(0)

    await wait_for_disconnect(Request({"type": "http"}, receive))

    assert messages == [{"type": "http.request"}]
