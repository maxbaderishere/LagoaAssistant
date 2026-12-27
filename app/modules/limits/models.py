"""Tables of the limits: counters that start over, and questions being answered."""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base


class CounterModel(Base):
    """How much of something was used within a window of time.

    Attributes:
        key: What is counted and whose it is, such as ``tokens:day:42``.
        used: Amount used in the current window.
        resets_at: End of the window; the counter starts from zero after it.
    """

    __tablename__ = "limit_counters"

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    used: Mapped[int] = mapped_column(BigInteger)
    resets_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AnswerSlotModel(Base):
    """A question of a user that is being answered now: one at a time.

    Attributes:
        user_id: Whose question it is.
        token: Names the request that holds the slot, so only that request frees it.
        expires_at: After this the slot is free even if a crashed server never freed it.
    """

    __tablename__ = "answer_slots"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    token: Mapped[str] = mapped_column(String(32))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
