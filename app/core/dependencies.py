"""FastAPI dependencies shared by every module.

The objects are created by the lifespan in ``main.py`` and kept in ``app.state``.
Each module keeps its own dependencies in its ``dependencies.py``.
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


def get_sessionmaker(request: Request) -> async_sessionmaker[AsyncSession]:
    """Return the session factory, for work that outlives the request."""
    sessions: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    return sessions


SessionmakerDep = Annotated[async_sessionmaker[AsyncSession], Depends(get_sessionmaker)]


async def get_db(sessions: SessionmakerDep) -> AsyncIterator[AsyncSession]:
    """Open a database session for the request; the code that uses it commits."""
    async with sessions() as session:
        yield session


# "function": closed when the endpoint returns. By default it would be closed after the response is sent,
# so clients that read slowly would hold every connection of the pool.
DbDep = Annotated[AsyncSession, Depends(get_db, scope="function")]
