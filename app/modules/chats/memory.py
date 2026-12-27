"""What a chat remembers: recent messages word for word, older ones as a summary.

The summary is updated in batches. Between two updates the messages waiting for
it are still sent along with the recent ones, so none falls between the two parts.
"""

import logging
from datetime import timedelta

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AISettings, LimitSettings
from app.core.exceptions import ModelError, ModelRefusedError, TooManyRequestsError
from app.gateway.types import AssistantMessage, InferenceRequest, Message, UserMessage
from app.infrastructure.ai.client import AIClient, within
from app.infrastructure.ai.registry import ModelRegistry
from app.modules.chats.models import MessageModel
from app.modules.chats.repository import MessageRepository
from app.modules.chats.texts import ask_helper
from app.modules.limits.service import LimitService

logger = logging.getLogger(__name__)

_SUMMARISED_CHARS = 2000
"""How much of each question and answer the summary is made from."""

_SHORTENED_CHARS = 500
"""How much is left of an old question or answer when the messages do not fit into the context."""

RETRY_AFTER = timedelta(minutes=10)
"""How long a failed summary waits for the next try: every try costs tokens."""

_PROMPT = """\
Update the short summary of a dialogue. Keep the important facts about the user, their tasks and \
what was agreed. Be brief. Write in the language of the user's messages. Reply with the summary only.

Current summary:
{summary}

New messages:
{dialogue}"""

_SUMMARY_INSTRUCTION = """\
Summary of the earlier part of this conversation, for your reference. \
Answer in the language of the user's messages.

{summary}"""


class ChatMemory:
    """Builds the request for an answer from what the chat remembers."""

    def __init__(self, session: AsyncSession, settings: AISettings) -> None:
        self._messages = MessageRepository(session)
        self._settings = settings

    async def request(self, chat_id: int, prompt: str, model_id: str) -> InferenceRequest:
        """Return what to send to the model to answer a new question of the chat."""
        summary = await self._messages.summary(chat_id)
        messages = await self._messages.latest(
            chat_id,
            # Twice the usual number: the summary may lag behind if its model failed
            limit=2 * (self._settings.keep_last + self._settings.summarise_every),
            after=summary.last_message_id if summary else 0,
        )
        conversation: list[Message] = []
        for question, answer in self._fitting(messages):
            conversation += [UserMessage(question), AssistantMessage(answer)]
        conversation.append(UserMessage(prompt))
        instructions = None
        # The text is empty if the model refused the very first messages
        if summary and summary.text:
            instructions = _SUMMARY_INSTRUCTION.format(summary=summary.text)
        return InferenceRequest(tuple(conversation), instructions, model_id)

    def _fitting(self, messages: list[MessageModel]) -> list[tuple[str, str]]:
        """Return the questions with their answers, the older ones shortened beyond ``max_context_chars``."""
        left = self._settings.max_context_chars
        history: list[tuple[str, str]] = []
        for message in reversed(messages):
            left -= len(message.prompt) + len(message.response)
            if left >= 0:
                history.append((message.prompt, message.response))
            else:
                history.append((_shorten(message.prompt), _shorten(message.response)))
        return history[::-1]


def _shorten(text: str) -> str:
    return text if len(text) <= _SHORTENED_CHARS else text[:_SHORTENED_CHARS] + "…"


async def write_summary(client: AIClient, summary: str, messages: list[MessageModel]) -> str:
    """Fold messages into the summary and return the new one.

    Raises:
        ModelError: The model did not answer.
    """
    dialogue = "\n".join(
        f"User: {message.prompt[:_SUMMARISED_CHARS]}\nAssistant: {message.response[:_SUMMARISED_CHARS]}"
        for message in messages
    )
    request = _PROMPT.format(summary=summary or "(empty so far)", dialogue=dialogue)
    return await ask_helper(client, request)


class MemoryKeeper:
    """Folds old messages of a chat into its summary once enough of them have piled up.

    Runs after the answer was sent, with a session of its own. A failure is only
    logged: the messages stay in the context, and an answer after ``RETRY_AFTER`` tries again.
    """

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        registry: ModelRegistry,
        settings: AISettings,
        limit_settings: LimitSettings,
    ) -> None:
        self._sessions = sessions
        self._registry = registry
        self._settings = settings
        self._limit_settings = limit_settings

    async def update(self, user_id: int, chat_id: int, model_id: str) -> None:
        """Update the summary of a chat if it is time to.

        Args:
            user_id: Who pays for it from their token budget.
            chat_id: The chat.
            model_id: The chat's own model, used if the summaries have no model of their own.
        """
        try:
            async with self._sessions() as session:
                await self._update(session, user_id, chat_id, model_id)
        except ModelError, TooManyRequestsError, SQLAlchemyError:
            logger.exception("Could not update the summary of chat %s", chat_id)

    async def _update(self, session: AsyncSession, user_id: int, chat_id: int, model_id: str) -> None:
        _, chat_client = self._registry.get(model_id)
        helper = self._registry.helper("summary", chat_client)
        if helper is None:
            return
        # Checked again under the claim: another answer may have just updated the summary
        if await self._batch(session, chat_id) is None:
            return
        limits = LimitService(session, self._limit_settings)
        task = f"summary:{chat_id}"
        if not await limits.claim(task, RETRY_AFTER):
            return
        if (batch := await self._batch(session, chat_id)) is not None:
            old_text, messages = batch
            async with limits.metered(user_id, helper, self._settings.max_answer_tokens) as client:
                try:
                    text = await within(
                        self._settings.helper_timeout, write_summary(client, old_text, messages)
                    )
                except ModelRefusedError:
                    # It would refuse these messages every time, and the later ones would never get in
                    logger.warning("Chat %s: messages up to %s are left out", chat_id, messages[-1].id)
                    text = old_text
            await MessageRepository(session).save_summary(chat_id, text, messages[-1].id)
        await limits.release(task)

    async def _batch(self, session: AsyncSession, chat_id: int) -> tuple[str, list[MessageModel]] | None:
        """Return the summary and the messages to fold into it, or None if too few have piled up."""
        repository = MessageRepository(session)
        summary = await repository.summary(chat_id)
        size, keep = self._settings.summarise_every, self._settings.keep_last
        messages = await repository.oldest(
            chat_id, limit=size + keep, after=summary.last_message_id if summary else 0
        )
        # The connection goes back to the pool while the model writes
        await session.commit()
        if len(messages) < size + keep:
            return None
        return summary.text if summary else "", messages[:size]
