"""Tables of chats, their messages and their summaries."""

from datetime import UTC, datetime

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base

TITLE_MAX_LENGTH = 100


def _now() -> datetime:
    return datetime.now(UTC)


class ChatModel(Base):
    """A conversation of a user.

    Attributes:
        id: Primary key.
        user_id: Whose chat it is.
        title: None until the first message names the chat.
        created_at: When the chat was created.
        updated_at: When the last message was added.
    """

    __tablename__ = "chats"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str | None] = mapped_column(String(TITLE_MAX_LENGTH))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MessageModel(Base):
    """One exchange of a chat: the user's prompt and the model's response."""

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    prompt: Mapped[str]
    response: Mapped[str]


class SummaryModel(Base):
    """Running summary of a chat's older messages.

    Attributes:
        chat_id: The chat; it has one summary.
        text: The summary.
        last_message_id: The newest message folded into the summary; later ones are not in it yet.
    """

    __tablename__ = "chat_summaries"

    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), primary_key=True)
    text: Mapped[str]
    last_message_id: Mapped[int]
