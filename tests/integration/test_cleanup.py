"""Removal of the ended counters in the background."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, insert, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.modules.limits.cleanup import purge_forever
from app.modules.limits.models import CounterModel

type Sessions = async_sessionmaker[AsyncSession]


@asynccontextmanager
async def running(sessions: Sessions, interval: float) -> AsyncIterator[asyncio.Task[None]]:
    """Run the removal for the duration of the block."""
    task = asyncio.create_task(purge_forever(sessions, interval))
    try:
        yield task
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def eventually(condition: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(5):
        while not await condition():  # noqa: ASYNC110  the database sets no event
            await asyncio.sleep(0.005)


async def add_counter(sessions: Sessions, key: str, ends_in: timedelta) -> None:
    async with sessions.begin() as session:
        await session.execute(insert(CounterModel).values(key=key, used=1, resets_at=func.now() + ends_in))


async def keys(sessions: Sessions) -> set[str]:
    async with sessions() as session:
        return set(await session.scalars(select(CounterModel.key)))


async def test_only_ended_counters_are_deleted(sessions: Sessions) -> None:
    await add_counter(sessions, "ended", timedelta(seconds=-1))
    await add_counter(sessions, "running", timedelta(minutes=1))

    async def purged() -> bool:
        return await keys(sessions) == {"running"}

    async with running(sessions, interval=3600):
        await eventually(purged)


async def test_removal_repeats(sessions: Sessions) -> None:
    async def empty() -> bool:
        return not await keys(sessions)

    async with running(sessions, interval=0.01):
        for key in ("first", "second"):
            await add_counter(sessions, key, timedelta(seconds=-1))
            await eventually(empty)


@pytest.mark.parametrize(
    "error", [OperationalError("DELETE", {}, Exception("gone")), ConnectionRefusedError("refused")], ids=type
)
async def test_removal_survives_a_database_error(
    engine: AsyncEngine, sessions: Sessions, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    failures = [error]

    class FlakySession(AsyncSession):
        async def execute(self, *args: Any, **kwargs: Any) -> Any:
            if failures:
                raise failures.pop()
            return await super().execute(*args, **kwargs)

    await add_counter(sessions, "ended", timedelta(seconds=-1))

    async def purged() -> bool:
        return not await keys(sessions)

    async with running(async_sessionmaker(engine, class_=FlakySession), interval=0.01):
        await eventually(purged)

    assert not failures
    assert [record.message for record in caplog.records if record.name == "app.modules.limits.cleanup"] == [
        "Could not delete the old limit counters"
    ]


async def test_cancel_stops_the_removal(sessions: Sessions) -> None:
    async with running(sessions, interval=3600) as task:
        await asyncio.sleep(0.02)
        assert not task.done()

        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task
