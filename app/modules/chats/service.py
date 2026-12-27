"""What users do with their chats, and how a question gets its answer."""

import logging
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cancellation import StopSignal, run_until_stopped
from app.core.config import AISettings
from app.core.exceptions import ChatNotFoundError, ModelError, NoModelsError, TooManyRequestsError
from app.infrastructure.ai.client import AIClient, within
from app.infrastructure.ai.registry import ModelRegistry
from app.modules.chats.memory import ChatMemory
from app.modules.chats.models import TITLE_MAX_LENGTH, ChatModel, MessageModel
from app.modules.chats.replies import asks_question, suggest_replies
from app.modules.chats.repository import ChatRepository, MessageRepository
from app.modules.chats.texts import answer_text
from app.modules.chats.titles import write_title
from app.modules.limits.service import LimitService

logger = logging.getLogger(__name__)


class ChatService:
    """Creates, lists, renames and deletes the chats of a user.

    Every method raises ``ChatNotFoundError`` for a chat that does not exist or
    belongs to someone else.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._chats = ChatRepository(session)
        self._messages = MessageRepository(session)

    async def create(self, user_id: int) -> ChatModel:
        """Create an empty chat. It gets a title from its first message."""
        chat = await self._chats.add(user_id)
        await self._session.commit()
        return chat

    async def page(self, user_id: int, limit: int, offset: int) -> list[ChatModel]:
        """Return the user's chats, most recently active first."""
        return await self._chats.page(user_id, limit, offset)

    async def get(self, user_id: int, chat_id: int) -> ChatModel:
        """Return a chat."""
        return _found(await self._chats.get(user_id, chat_id))

    async def rename(self, user_id: int, chat_id: int, title: str) -> ChatModel:
        """Rename a chat."""
        chat = _found(await self._chats.rename(user_id, chat_id, title))
        await self._session.commit()
        return chat

    async def delete(self, user_id: int, chat_id: int) -> None:
        """Delete a chat with all its messages."""
        if not await self._chats.delete(user_id, chat_id):
            raise ChatNotFoundError("Chat not found")
        await self._session.commit()

    async def messages(
        self, user_id: int, chat_id: int, limit: int, before: int | None
    ) -> list[MessageModel]:
        """Return the newest messages of a chat, or those before a message, oldest first."""
        await self.get(user_id, chat_id)
        return await self._messages.latest(chat_id, limit, before=before)

    async def add_message(
        self, user_id: int, chat_id: int, prompt: str, response: str
    ) -> tuple[ChatModel, bool]:
        """Save a question with its answer.

        Returns:
            The chat, and whether it was named just now, after the question.
        """
        chat = _found(await self._chats.get(user_id, chat_id, lock=True))
        await self._messages.add(chat, prompt, response)
        unnamed = chat.title is None
        if unnamed:
            chat.title = " ".join(prompt.split())[:TITLE_MAX_LENGTH]
        await self._session.commit()
        return chat, unnamed

    async def improve_title(self, user_id: int, chat: ChatModel, title: str) -> ChatModel:
        """Replace the title made from the question, unless the user has renamed the chat since."""
        renamed = await self._chats.rename(user_id, chat.id, title, replacing=chat.title)
        await self._session.commit()
        return renamed or await self.get(user_id, chat.id)


@dataclass(frozen=True, slots=True)
class Answer:
    """The model's answer, which model wrote it, and the updated chat."""

    text: str
    model_id: str
    chat: ChatModel


class AnswerService:
    """Asks the models on behalf of a user, within the user's limits.

    No database connection is held while a model writes: an answer takes up to
    minutes, and a few of them would use up the pool.
    """

    def __init__(
        self, session: AsyncSession, limits: LimitService, registry: ModelRegistry, settings: AISettings
    ) -> None:
        self._session = session
        self._limits = limits
        self._registry = registry
        self._settings = settings
        self._chats = ChatService(session)
        self._messages = MessageRepository(session)
        self._memory = ChatMemory(session, settings)

    async def answer(
        self, user_id: int, chat_id: int, prompt: str, model_id: str | None, stopped: StopSignal
    ) -> Answer:
        """Answer a question with what the chat remembers, and save both.

        Nothing is saved if the model fails or the user stops it before the answer is ready.

        Args:
            user_id: Who asks.
            chat_id: Where they ask.
            prompt: The question.
            model_id: The model to ask; None for the default one.
            stopped: Returns once the user no longer waits.

        Raises:
            ChatNotFoundError: The user has no such chat, or it was deleted meanwhile.
            UnknownModelError: There is no such model.
            NoModelsError: No model is available at all.
            TooManyRequestsError: The user is over a limit.
            ModelError: The model did not give a usable answer.
            ClientClosedRequestError: The user stopped the request.
        """
        model_id, client = self._registry.get(model_id)
        await self._chats.get(user_id, chat_id)  # 404 before anything is counted
        async with self._limits.answer_slot(user_id, self._slot_lifetime):
            text = await self._ask(user_id, chat_id, prompt, client, stopped)
            chat, unnamed = await self._chats.add_message(user_id, chat_id, prompt, text)
        if unnamed:
            chat = await self._name(user_id, chat, prompt, text, client)
        return Answer(text, model_id, chat)

    async def suggestions(self, user_id: int, chat_id: int) -> list[str]:
        """Return quick replies to the chat's last answer; none if it asks nothing or no model can help.

        Raises:
            ChatNotFoundError: The user has no such chat.
            TooManyRequestsError: The user is over a limit.
        """
        last = await self._chats.messages(user_id, chat_id, limit=1, before=None)
        if not last or not asks_question(last[0].response):
            return []
        try:
            _, chat_client = self._registry.get()
        except NoModelsError:
            return []
        helper = self._registry.helper("quick_replies", chat_client)
        if helper is None:
            return []
        await self._limits.count_suggestions(user_id)
        async with self._limits.metered(user_id, helper, self._settings.max_answer_tokens) as client:
            try:
                return await within(self._settings.helper_timeout, suggest_replies(client, last[0].response))
            except ModelError:
                logger.exception("Could not suggest replies for chat %s", chat_id)
                return []

    @property
    def _slot_lifetime(self) -> timedelta:
        """Longest time an answer can take, with a reserve for the database."""
        return timedelta(seconds=self._settings.answer_timeout + 60)

    async def _ask(
        self, user_id: int, chat_id: int, prompt: str, client: AIClient, stopped: StopSignal
    ) -> str:
        """Return the model's answer to the question and charge the user for it."""
        request = await self._memory.request(chat_id, prompt)
        await self._session.commit()
        async with self._limits.metered(
            user_id, client, self._settings.max_answer_tokens, request.estimated_tokens
        ) as metered:
            await self._limits.count_message(user_id)
            answering = run_until_stopped(metered.generate(request), stopped)
            completion = await within(self._settings.answer_timeout, answering)
        return answer_text(completion)

    async def _name(
        self, user_id: int, chat: ChatModel, prompt: str, answer: str, chat_client: AIClient
    ) -> ChatModel:
        """Give a new chat a better title than its first question; a failure keeps the question."""
        helper = self._registry.helper("title", chat_client)
        if helper is None:
            return chat
        title = ""
        try:
            async with self._limits.metered(user_id, helper, self._settings.max_answer_tokens) as client:
                title = await within(self._settings.helper_timeout, write_title(client, prompt, answer))
        except ModelError, TooManyRequestsError:
            logger.exception("Could not make up a title for chat %s", chat.id)
        if not title:
            # The user may have renamed the chat in the meantime
            return await self._chats.get(user_id, chat.id)
        return await self._chats.improve_title(user_id, chat, title)


def _found(chat: ChatModel | None) -> ChatModel:
    if chat is None:
        raise ChatNotFoundError("Chat not found")
    return chat
