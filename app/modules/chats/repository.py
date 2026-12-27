"""Chats, messages and summaries in the database."""

from datetime import UTC, datetime

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chats.models import ChatModel, MessageModel, SummaryModel


class ChatRepository:
    """Reads and changes chats. Another user's chat is treated as missing. Never commits."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, user_id: int) -> ChatModel:
        """Add an empty chat."""
        chat = ChatModel(user_id=user_id)
        self._session.add(chat)
        await self._session.flush()
        return chat

    async def page(self, user_id: int, limit: int, offset: int) -> list[ChatModel]:
        """Return the user's chats, most recently active first."""
        query = (
            select(ChatModel)
            .where(ChatModel.user_id == user_id)
            .order_by(ChatModel.updated_at.desc(), ChatModel.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return [*await self._session.scalars(query)]

    async def get(self, user_id: int, chat_id: int, *, lock: bool = False) -> ChatModel | None:
        """Return the chat as it is in the database now.

        Args:
            user_id: Who asks for it.
            chat_id: The chat.
            lock: Keep others from changing or deleting it until commit.
        """
        query = (
            select(ChatModel)
            .where(ChatModel.id == chat_id, ChatModel.user_id == user_id)
            .execution_options(populate_existing=True)
        )
        return await self._session.scalar(query.with_for_update() if lock else query)

    async def rename(
        self, user_id: int, chat_id: int, title: str, *, replacing: str | None = None
    ) -> ChatModel | None:
        """Change the title and return the chat, or None if there is nothing to rename.

        Args:
            user_id: Whose chat it is.
            chat_id: The chat.
            title: The new title.
            replacing: If given, rename only while the chat still has this title.
        """
        query = update(ChatModel).where(ChatModel.id == chat_id, ChatModel.user_id == user_id)
        if replacing is not None:
            query = query.where(ChatModel.title == replacing)
        return await self._session.scalar(
            query.values(title=title).returning(ChatModel).execution_options(populate_existing=True)
        )

    async def delete(self, user_id: int, chat_id: int) -> bool:
        """Delete the chat with its messages and summary; False if there is no such chat."""
        query = (
            delete(ChatModel)
            .where(ChatModel.id == chat_id, ChatModel.user_id == user_id)
            .returning(ChatModel.id)
        )
        return await self._session.scalar(query) is not None


class MessageRepository:
    """Reads and adds messages and the summaries that replace old ones. Never commits."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, chat: ChatModel, prompt: str, response: str) -> None:
        """Add a message and mark the chat as active now."""
        self._session.add(MessageModel(chat_id=chat.id, prompt=prompt, response=response))
        chat.updated_at = datetime.now(UTC)
        await self._session.flush()

    async def latest(
        self, chat_id: int, limit: int, *, after: int = 0, before: int | None = None
    ) -> list[MessageModel]:
        """Return the newest messages of a chat, oldest first.

        Args:
            chat_id: The chat.
            limit: At most this many messages.
            after: Only messages newer than this id.
            before: Only messages older than this id.
        """
        query = (
            select(MessageModel)
            .where(MessageModel.chat_id == chat_id, MessageModel.id > after)
            .order_by(MessageModel.id.desc())
            .limit(limit)
        )
        if before is not None:
            query = query.where(MessageModel.id < before)
        return [*await self._session.scalars(query)][::-1]

    async def oldest(self, chat_id: int, limit: int, *, after: int) -> list[MessageModel]:
        """Return the first messages of a chat newer than this id, oldest first."""
        query = (
            select(MessageModel)
            .where(MessageModel.chat_id == chat_id, MessageModel.id > after)
            .order_by(MessageModel.id)
            .limit(limit)
        )
        return [*await self._session.scalars(query)]

    async def summary(self, chat_id: int) -> SummaryModel | None:
        """Return the summary of a chat, or None if there is none yet."""
        return await self._session.get(SummaryModel, chat_id, populate_existing=True)

    async def save_summary(self, chat_id: int, text: str, last_message_id: int) -> None:
        """Store the summary of a chat unless a newer one was stored in the meantime."""
        fresh = insert(SummaryModel).values(chat_id=chat_id, text=text, last_message_id=last_message_id)
        await self._session.execute(
            fresh.on_conflict_do_update(
                index_elements=[SummaryModel.chat_id],
                set_={"text": fresh.excluded.text, "last_message_id": fresh.excluded.last_message_id},
                where=SummaryModel.last_message_id < fresh.excluded.last_message_id,
            )
        )
