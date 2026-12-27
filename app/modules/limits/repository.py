"""Counters and answer slots in the database.

Each change is one ``INSERT ... ON CONFLICT DO UPDATE``, so parallel requests,
also those of other server processes, cannot slip past a limit between a read and a write.
The time is always the database's, so the clocks of the servers do not matter.
"""

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import case, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.limits.models import AnswerSlotModel, CounterModel


@dataclass(frozen=True, slots=True)
class Counter:
    """State of a counter.

    Attributes:
        used: Amount used in the current window.
        resets_in: Whole seconds until the counter starts over; 0 if nothing was used yet.
    """

    used: int
    resets_in: int


def _state(used: int, resets_at: datetime, now: datetime) -> Counter:
    return Counter(used, math.ceil((resets_at - now).total_seconds()))


class LimitRepository:
    """Reads and changes the counters and the slots. Never commits."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, key: str, amount: int, window: timedelta) -> Counter:
        """Add to a counter, starting it over if its window has ended, and return its new state.

        A negative amount takes back what was added before; a counter never goes below zero,
        even if its window has ended in between.
        """
        fresh = insert(CounterModel).values(key=key, used=max(amount, 0), resets_at=func.now() + window)
        ended = CounterModel.resets_at <= func.now()
        statement = fresh.on_conflict_do_update(
            index_elements=[CounterModel.key],
            set_={
                "used": case(
                    (ended, fresh.excluded.used), else_=func.greatest(CounterModel.used + amount, 0)
                ),
                "resets_at": case((ended, fresh.excluded.resets_at), else_=CounterModel.resets_at),
            },
        ).returning(CounterModel.used, CounterModel.resets_at, func.now())
        used, resets_at, now = (await self._session.execute(statement)).one()
        return _state(used, resets_at, now)

    async def get(self, key: str) -> Counter:
        """Return the state of a counter."""
        query = select(CounterModel.used, CounterModel.resets_at, func.now()).where(
            CounterModel.key == key, CounterModel.resets_at > func.now()
        )
        row = (await self._session.execute(query)).one_or_none()
        return _state(*row) if row else Counter(used=0, resets_in=0)

    async def reset(self, key: str) -> None:
        """Forget a counter."""
        await self._session.execute(delete(CounterModel).where(CounterModel.key == key))

    async def purge(self) -> None:
        """Delete the counters whose window has ended."""
        await self._session.execute(delete(CounterModel).where(CounterModel.resets_at <= func.now()))

    async def take_slot(self, user_id: int, token: str, lifetime: timedelta) -> bool:
        """Take the user's answer slot; False if another request holds it."""
        fresh = insert(AnswerSlotModel).values(user_id=user_id, token=token, expires_at=func.now() + lifetime)
        statement = fresh.on_conflict_do_update(
            index_elements=[AnswerSlotModel.user_id],
            set_={"token": fresh.excluded.token, "expires_at": fresh.excluded.expires_at},
            where=AnswerSlotModel.expires_at <= func.now(),
        ).returning(AnswerSlotModel.user_id)
        return await self._session.scalar(statement) is not None

    async def free_slot(self, user_id: int, token: str) -> None:
        """Free the user's slot if this request still holds it."""
        await self._session.execute(
            delete(AnswerSlotModel).where(AnswerSlotModel.user_id == user_id, AnswerSlotModel.token == token)
        )
