"""Removal of old counters, which would otherwise pile up for every address that ever called."""

import asyncio
import logging

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.modules.limits.repository import LimitRepository

logger = logging.getLogger(__name__)

CLEANUP_INTERVAL = 3600.0
"""Seconds between two removals."""


async def purge_forever(
    sessions: async_sessionmaker[AsyncSession], interval: float = CLEANUP_INTERVAL
) -> None:
    """Delete the ended counters now and then, until cancelled. A failure waits for the next time."""
    while True:
        try:
            async with sessions.begin() as session:
                await LimitRepository(session).purge()
        except SQLAlchemyError, OSError:
            logger.exception("Could not delete the old limit counters")
        await asyncio.sleep(interval)
