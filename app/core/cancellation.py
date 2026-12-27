"""Stopping work the user no longer waits for."""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

from fastapi import Request

from app.core.exceptions import ClientClosedRequestError

type StopSignal = Callable[[], Coroutine[Any, Any, None]]
"""Returns once the user has stopped the request."""


async def wait_for_disconnect(request: Request) -> None:
    """Return once the client closes the connection, for example with a stop button.

    The server notices a closed connection only while it is listening, so this
    has to run all the time. The body of the request must be read already.
    """
    while (await request.receive())["type"] != "http.disconnect":
        pass


async def run_until_stopped[T](work: Awaitable[T], stopped: StopSignal) -> T:
    """Do the work, but cancel it as soon as the user stops the request.

    Raises:
        ClientClosedRequestError: The user stopped the request.
    """
    working = asyncio.ensure_future(work)
    waiting = asyncio.create_task(stopped())
    try:
        await asyncio.wait({working, waiting}, return_when=asyncio.FIRST_COMPLETED)
        if waiting.done():
            raise ClientClosedRequestError("The request was stopped")
        return working.result()
    finally:
        working.cancel()
        waiting.cancel()
        await asyncio.gather(working, waiting, return_exceptions=True)
