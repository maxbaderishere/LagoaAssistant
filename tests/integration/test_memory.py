"""What a chat remembers: the recent messages word for word and the summary of the older ones."""

import asyncio
import logging
import re
from datetime import timedelta

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AISettings, HelperModelSpec, LimitSettings
from app.core.exceptions import ModelRefusedError, ModelUnavailableError
from app.gateway.types import AssistantMessage, Completion, InferenceRequest, UserMessage
from app.infrastructure.ai.client import AIClient
from app.infrastructure.ai.registry import ModelInfo, ModelRegistry
from app.modules.auth.models import UserModel
from app.modules.chats.memory import ChatMemory, MemoryKeeper
from app.modules.chats.models import ChatModel, MessageModel, SummaryModel
from app.modules.chats.repository import MessageRepository
from app.modules.limits.service import LimitService
from tests.fakes import FakeAI

type Sessions = async_sessionmaker[AsyncSession]


class LosslessSummariser(AIClient):
    """Its "summary" lists every message it was made from, such as ``q1/a1 q2/a2``."""

    def __init__(self) -> None:
        self.error: Exception | None = None

    async def _complete(self, request: InferenceRequest) -> Completion:
        if self.error is not None:
            raise self.error
        prompt = request.messages[-1].text
        known = re.findall(r"q\d+/a\d+", prompt)
        new = [f"{q}/{a}" for q, a in re.findall(r"User: (q\d+)\nAssistant: (a\d+)", prompt)]
        return Completion(" ".join(known + new), "stop", None)


@pytest.fixture
async def chat(session: AsyncSession, user: UserModel) -> ChatModel:
    chat = ChatModel(user_id=user.id, title="A chat")
    session.add(chat)
    await session.commit()
    return chat


@pytest.fixture
def keeper(
    sessions: Sessions, registry: ModelRegistry, ai_settings: AISettings, limit_settings: LimitSettings
) -> MemoryKeeper:
    return MemoryKeeper(sessions, registry, ai_settings, limit_settings)


async def add_messages(session: AsyncSession, chat: ChatModel, count: int) -> list[MessageModel]:
    """Add messages ``q1``/``a1``, ``q2``/``a2``..."""
    messages = [MessageModel(chat_id=chat.id, prompt=f"q{n}", response=f"a{n}") for n in range(1, count + 1)]
    session.add_all(messages)
    await session.commit()
    return messages


async def stored_summary(sessions: Sessions, chat: ChatModel) -> tuple[str, int] | None:
    """Return the text of the chat's summary and the last message in it."""
    async with sessions() as session:
        summary = await session.get(SummaryModel, chat.id)
        return (summary.text, summary.last_message_id) if summary else None


def remembered(request: InferenceRequest) -> tuple[list[str], list[str]]:
    """Return the messages covered by the summary and those sent word for word."""
    *history, question = request.messages
    assert isinstance(question, UserMessage)
    assert [type(message) for message in history] == [UserMessage, AssistantMessage] * (len(history) // 2)
    texts = [message.text for message in history]
    verbatim = [f"{q}/{a}" for q, a in zip(texts[::2], texts[1::2], strict=True)]
    return re.findall(r"q\d+/a\d+", request.instructions or ""), verbatim


def numbered(count: int) -> list[str]:
    return [f"q{n}/a{n}" for n in range(1, count + 1)]


# ---------- no message is lost ----------


@pytest.mark.parametrize(("keep_last", "summarise_every"), [(1, 1), (1, 4), (2, 3), (4, 1), (3, 5)])
async def test_every_message_is_either_in_the_context_or_in_the_summary(
    keeper: MemoryKeeper,
    sessions: Sessions,
    registry: ModelRegistry,
    chat: ChatModel,
    ai_settings: AISettings,
    keep_last: int,
    summarise_every: int,
) -> None:
    ai_settings.keep_last, ai_settings.summarise_every = keep_last, summarise_every
    registry.add_helper("summary", LosslessSummariser())

    for n in range(1, 21):
        async with sessions() as session:
            summarised, verbatim = remembered(
                await ChatMemory(session, ai_settings).request(chat.id, "?", "fake")
            )
            assert summarised + verbatim == numbered(n - 1)
            assert min(n - 1, keep_last) <= len(verbatim) < keep_last + summarise_every

            session.add(MessageModel(chat_id=chat.id, prompt=f"q{n}", response=f"a{n}"))
            await session.commit()
        await keeper.update(chat.user_id, chat.id, "fake")


async def test_memory_catches_up_after_the_summary_model_has_failed(
    client: AsyncClient,
    chat: ChatModel,
    registry: ModelRegistry,
    chat_ai: FakeAI,
    limits: LimitService,
    limit_settings: LimitSettings,
) -> None:
    limit_settings.messages_per_minute = 100
    summariser = LosslessSummariser()
    registry.add_helper("summary", summariser)

    async def ask(numbers: range) -> None:
        for n in numbers:
            chat_ai.text = f"a{n}"
            response = await client.post(f"/api/chats/{chat.id}/messages", json={"prompt": f"q{n}"})
            assert response.status_code == 200, response.text

    summariser.error = ModelUnavailableError("down")
    await ask(range(1, 12))
    # 2 * (keep_last + summarise_every) messages still fit
    assert remembered(chat_ai.requests[-1]) == ([], numbered(10))
    await ask(range(12, 16))

    summariser.error = None
    await limits.release(f"summary:{chat.id}")  # RETRY_AFTER has passed
    await ask(range(16, 25))

    summarised, verbatim = remembered(chat_ai.requests[-1])
    assert summarised + verbatim == numbered(23)
    assert len(verbatim) < 5


# ---------- the context ----------


async def test_first_question_has_only_itself_as_context(
    session: AsyncSession, chat: ChatModel, ai_settings: AISettings
) -> None:
    request = await ChatMemory(session, ai_settings).request(chat.id, "Hi!", "fake")

    assert request == InferenceRequest((UserMessage("Hi!"),), model="fake")


async def test_context_has_nothing_of_other_chats(
    session: AsyncSession, chat: ChatModel, user: UserModel, ai_settings: AISettings
) -> None:
    other = ChatModel(user_id=user.id)
    session.add(other)
    await session.commit()
    [message] = await add_messages(session, other, 1)
    session.add(SummaryModel(chat_id=other.id, text="Secret", last_message_id=message.id - 1))
    await session.commit()

    request = await ChatMemory(session, ai_settings).request(chat.id, "Hi!", "fake")

    assert request == InferenceRequest((UserMessage("Hi!"),), model="fake")


@pytest.mark.parametrize(
    ("max_chars", "whole"), [(6000, 3), (4000, 2), (3999, 1), (2000, 1), (1999, 0), (1, 0)]
)
async def test_older_messages_that_do_not_fit_are_shortened_but_never_left_out(
    session: AsyncSession, chat: ChatModel, ai_settings: AISettings, max_chars: int, whole: int
) -> None:
    ai_settings.max_context_chars = max_chars
    session.add_all(MessageModel(chat_id=chat.id, prompt="q" * 1000, response="a" * 1000) for _ in range(3))
    await session.commit()

    request = await ChatMemory(session, ai_settings).request(chat.id, "A question", "fake")

    lengths = [len(message.text) for message in request.messages[:-1]]
    assert lengths == [501] * 2 * (3 - whole) + [1000] * 2 * whole


async def test_short_messages_are_never_shortened(
    session: AsyncSession, chat: ChatModel, ai_settings: AISettings
) -> None:
    ai_settings.max_context_chars = 1
    await add_messages(session, chat, 3)

    assert remembered(await ChatMemory(session, ai_settings).request(chat.id, "?", "fake")) == (
        [],
        numbered(3),
    )


async def test_summary_is_taken_literally(
    session: AsyncSession, chat: ChatModel, ai_settings: AISettings
) -> None:
    session.add(SummaryModel(chat_id=chat.id, text="Uses {summary} and {0} in Python", last_message_id=1))
    await session.commit()

    request = await ChatMemory(session, ai_settings).request(chat.id, "Hi!", "fake")

    assert request.instructions is not None
    assert request.instructions.endswith("\n\nUses {summary} and {0} in Python")


async def test_empty_summary_is_not_sent(
    session: AsyncSession, chat: ChatModel, ai_settings: AISettings
) -> None:
    session.add(SummaryModel(chat_id=chat.id, text="", last_message_id=1))
    await session.commit()

    assert (await ChatMemory(session, ai_settings).request(chat.id, "Hi!", "fake")).instructions is None


# ---------- keeping it up to date ----------


async def test_nothing_is_summarised_until_a_batch_has_piled_up(
    keeper: MemoryKeeper, session: AsyncSession, sessions: Sessions, chat: ChatModel, helper_ai: FakeAI
) -> None:
    await add_messages(session, chat, 4)

    await keeper.update(chat.user_id, chat.id, "fake")

    assert helper_ai.requests == []
    assert await stored_summary(sessions, chat) is None


async def test_oldest_batch_is_summarised(
    keeper: MemoryKeeper, session: AsyncSession, sessions: Sessions, chat: ChatModel, helper_ai: FakeAI
) -> None:
    messages = await add_messages(session, chat, 5)

    await keeper.update(chat.user_id, chat.id, "fake")

    assert await stored_summary(sessions, chat) == ("Helper text", messages[2].id)
    assert "User: q3\nAssistant: a3" in helper_ai.requests[0].messages[0].text
    assert "q4" not in helper_ai.requests[0].messages[0].text


async def test_next_batch_is_added_to_the_summary(
    keeper: MemoryKeeper, session: AsyncSession, sessions: Sessions, chat: ChatModel, helper_ai: FakeAI
) -> None:
    messages = await add_messages(session, chat, 8)
    helper_ai.text = "First"
    await keeper.update(chat.user_id, chat.id, "fake")
    helper_ai.text = "Second"

    await keeper.update(chat.user_id, chat.id, "fake")

    assert await stored_summary(sessions, chat) == ("Second", messages[5].id)
    request = helper_ai.requests[1].messages[0].text
    assert "Current summary:\nFirst\n" in request
    assert "q3" not in request
    assert "q4" in request


@pytest.mark.parametrize("failure", ["error", "empty", "timeout"])
async def test_failed_summary_keeps_the_previous_one(
    keeper: MemoryKeeper,
    session: AsyncSession,
    sessions: Sessions,
    chat: ChatModel,
    helper_ai: FakeAI,
    ai_settings: AISettings,
    caplog: pytest.LogCaptureFixture,
    failure: str,
) -> None:
    messages = await add_messages(session, chat, 8)
    session.add(SummaryModel(chat_id=chat.id, text="Previous", last_message_id=messages[2].id))
    await session.commit()
    if failure == "error":
        helper_ai.error = ModelUnavailableError("down")
    elif failure == "empty":
        helper_ai.text = "<think>Hm</think> "
    else:
        ai_settings.helper_timeout = 0.02
        helper_ai.during = asyncio.Event().wait

    with caplog.at_level(logging.ERROR, "app.modules.chats.memory"):
        await keeper.update(chat.user_id, chat.id, "fake")

    assert len(helper_ai.requests) == 1
    assert await stored_summary(sessions, chat) == ("Previous", messages[2].id)
    assert f"Could not update the summary of chat {chat.id}" in caplog.text


async def test_failed_summary_is_not_tried_again_at_once(
    keeper: MemoryKeeper, session: AsyncSession, chat: ChatModel, helper_ai: FakeAI
) -> None:
    await add_messages(session, chat, 5)
    helper_ai.error = ModelUnavailableError("down")

    for _ in range(3):
        await keeper.update(chat.user_id, chat.id, "fake")

    assert len(helper_ai.requests) == 1


async def test_messages_the_model_refuses_to_summarise_do_not_block_the_later_ones(
    keeper: MemoryKeeper, session: AsyncSession, sessions: Sessions, chat: ChatModel, helper_ai: FakeAI
) -> None:
    messages = await add_messages(session, chat, 11)
    session.add(SummaryModel(chat_id=chat.id, text="Previous", last_message_id=messages[2].id))
    await session.commit()
    helper_ai.error = ModelRefusedError("no")
    await keeper.update(chat.user_id, chat.id, "fake")
    assert await stored_summary(sessions, chat) == ("Previous", messages[5].id)

    helper_ai.error = None
    await keeper.update(chat.user_id, chat.id, "fake")

    assert await stored_summary(sessions, chat) == ("Helper text", messages[8].id)


async def test_parallel_updates_summarise_a_batch_once(
    keeper: MemoryKeeper, session: AsyncSession, chat: ChatModel, helper_ai: FakeAI
) -> None:
    await add_messages(session, chat, 5)
    helper_ai.during = lambda: asyncio.sleep(0.03)

    await asyncio.gather(*(keeper.update(chat.user_id, chat.id, "fake") for _ in range(5)))

    assert len(helper_ai.requests) == 1


async def test_batch_summarised_just_before_the_claim_is_not_summarised_again(
    keeper: MemoryKeeper,
    session: AsyncSession,
    sessions: Sessions,
    chat: ChatModel,
    helper_ai: FakeAI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    messages = await add_messages(session, chat, 5)
    claim = LimitService.claim

    async def claim_late(self: LimitService, task: str, lifetime: timedelta) -> bool:
        async with sessions() as other:
            await MessageRepository(other).save_summary(chat.id, "By another answer", messages[2].id)
            await other.commit()
        return await claim(self, task, lifetime)

    monkeypatch.setattr(LimitService, "claim", claim_late)

    await keeper.update(chat.user_id, chat.id, "fake")

    assert helper_ai.requests == []
    assert await stored_summary(sessions, chat) == ("By another answer", messages[2].id)


async def test_summary_waits_when_the_budget_is_spent(
    keeper: MemoryKeeper,
    session: AsyncSession,
    sessions: Sessions,
    chat: ChatModel,
    helper_ai: FakeAI,
    limits: LimitService,
    limit_settings: LimitSettings,
) -> None:
    limit_settings.tokens_per_day = 1
    async with limits.metered(chat.user_id, FakeAI(tokens=1), 1) as ai:
        await ai.generate(InferenceRequest((UserMessage("?"),)))
    await add_messages(session, chat, 5)

    await keeper.update(chat.user_id, chat.id, "fake")

    assert helper_ai.requests == []
    assert await stored_summary(sessions, chat) is None


async def test_summary_finished_late_does_not_replace_a_newer_one(
    keeper: MemoryKeeper, session: AsyncSession, sessions: Sessions, chat: ChatModel, helper_ai: FakeAI
) -> None:
    messages = await add_messages(session, chat, 8)

    async def save_newer() -> None:
        async with sessions() as other:
            await MessageRepository(other).save_summary(chat.id, "Newer", messages[5].id)
            await other.commit()

    helper_ai.during = save_newer

    await keeper.update(chat.user_id, chat.id, "fake")

    assert await stored_summary(sessions, chat) == ("Newer", messages[5].id)


async def test_chat_deleted_while_its_summary_is_written_leaves_nothing(
    keeper: MemoryKeeper,
    session: AsyncSession,
    sessions: Sessions,
    chat: ChatModel,
    helper_ai: FakeAI,
    limits: LimitService,
) -> None:
    await add_messages(session, chat, 5)
    helper_ai.tokens = 7

    async def delete_chat() -> None:
        async with sessions() as other:
            await other.execute(delete(ChatModel).where(ChatModel.id == chat.id))
            await other.commit()

    helper_ai.during = delete_chat

    await keeper.update(chat.user_id, chat.id, "fake")

    assert await stored_summary(sessions, chat) is None
    assert [*await session.scalars(select(MessageModel.id))] == []
    assert (await limits.usage(chat.user_id)).tokens.used == 7


async def test_tokens_of_the_summary_are_charged(
    keeper: MemoryKeeper, session: AsyncSession, chat: ChatModel, helper_ai: FakeAI, limits: LimitService
) -> None:
    await add_messages(session, chat, 5)
    helper_ai.tokens = 7

    await keeper.update(chat.user_id, chat.id, "fake")

    assert (await limits.usage(chat.user_id)).tokens.used == 7


async def test_tokens_of_a_failed_summary_are_charged(
    keeper: MemoryKeeper, session: AsyncSession, chat: ChatModel, helper_ai: FakeAI, limits: LimitService
) -> None:
    await add_messages(session, chat, 5)
    helper_ai.error = ModelUnavailableError("down", tokens=7)

    await keeper.update(chat.user_id, chat.id, "fake")

    assert (await limits.usage(chat.user_id)).tokens.used == 7


@pytest.mark.parametrize(
    ("spec", "summary"),
    [
        (None, "By the chat's model"),
        (HelperModelSpec(provider="ollama", model="gone", fallback="chat"), "By the chat's model"),
        (HelperModelSpec(provider="ollama", model="gone"), None),
    ],
)
async def test_model_of_the_chat_replaces_a_missing_summary_model_only_if_allowed(
    app: FastAPI,
    client: AsyncClient,
    session: AsyncSession,
    sessions: Sessions,
    chat: ChatModel,
    chat_ai: FakeAI,
    spec: HelperModelSpec | None,
    summary: str | None,
) -> None:
    other_ai = FakeAI("By another model")
    registry = ModelRegistry("other", {"summary": spec})
    registry.add_chat_model(ModelInfo("other", "Other", "groq"), other_ai)
    registry.add_chat_model(ModelInfo("fake", "Fake", "groq"), chat_ai)
    app.state.models = registry
    chat_ai.text = "By the chat's model"
    messages = await add_messages(session, chat, 4)

    await client.post(f"/api/chats/{chat.id}/messages", json={"prompt": "q5", "model": "fake"})

    assert await stored_summary(sessions, chat) == (summary and (summary, messages[2].id))
    assert other_ai.requests == []
