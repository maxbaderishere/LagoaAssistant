"""One call to a model without a chat: what is passed on, what it costs and what stops it."""

import asyncio

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AISettings, LimitSettings
from app.core.exceptions import (
    ClientClosedRequestError,
    ModelRefusedError,
    ModelUnavailableError,
    NoModelsError,
    ServiceBudgetError,
    TokenBudgetError,
    TooManyRequestsError,
    UnknownModelError,
)
from app.gateway.service import Caller, InferenceService
from app.gateway.types import AssistantMessage, InferenceRequest, TokenUsage, UserMessage
from app.infrastructure.ai.registry import ModelInfo, ModelRegistry
from app.modules.chats.models import ChatModel, MessageModel
from app.modules.limits.service import LimitService
from tests.fakes import FakeAI

CALLER = Caller(user_id=1)
QUESTION = InferenceRequest((UserMessage("Hi"),))


async def never() -> None:
    """Nobody stops the request."""
    await asyncio.Event().wait()


async def anyone() -> None:
    """The caller has no limits of its own."""


@pytest.fixture
def inference(limits: LimitService, registry: ModelRegistry, ai_settings: AISettings) -> InferenceService:
    return InferenceService(limits, registry, ai_settings)


async def spent(limits: LimitService) -> int:
    return (await limits.usage(CALLER.user_id)).tokens.used


async def test_request_without_a_chat_is_answered_and_leaves_no_chat(
    inference: InferenceService, chat_ai: FakeAI, helper_ai: FakeAI, session: AsyncSession
) -> None:
    chat_ai.tokens = 7
    request = InferenceRequest(
        (UserMessage("Hi"), AssistantMessage("Hello"), UserMessage("Bye")), "Be brief", "fake"
    )

    response = await inference.generate(request, CALLER, never, anyone)

    assert response.model == "fake"
    assert response.completion.text == "An answer."
    assert response.completion.finish_reason == "stop"
    assert response.completion.usage == TokenUsage(0, 7)
    assert chat_ai.requests == [request]
    assert helper_ai.requests == []
    for model in (ChatModel, MessageModel):
        assert await session.scalar(select(func.count()).select_from(model)) == 0


@pytest.mark.parametrize("text", ["<think>Hm</think> Yes", "  spaced\n\n", "", "Hel\0lo"])
async def test_text_is_passed_on_unchanged(inference: InferenceService, chat_ai: FakeAI, text: str) -> None:
    chat_ai.text = text

    assert (await inference.generate(QUESTION, CALLER, never, anyone)).completion.text == text


# ---------- the model ----------


async def test_default_model_answers_unless_another_is_picked(
    inference: InferenceService, registry: ModelRegistry
) -> None:
    registry.add_chat_model(ModelInfo("other", "Other", "groq"), FakeAI("Another answer."))
    picked = InferenceRequest(QUESTION.messages, model="other")

    answers = [await inference.generate(request, CALLER, never, anyone) for request in (QUESTION, picked)]

    assert [(answer.model, answer.completion.text) for answer in answers] == [
        ("fake", "An answer."),
        ("other", "Another answer."),
    ]


async def test_missing_model_is_reported_before_anything_else(
    limits: LimitService, inference: InferenceService, ai_settings: AISettings
) -> None:
    async def admit() -> None:
        pytest.fail("The request must not get this far")

    with pytest.raises(UnknownModelError):
        await inference.generate(InferenceRequest(QUESTION.messages, model="nope"), CALLER, never, admit)
    with pytest.raises(NoModelsError):
        empty = InferenceService(limits, ModelRegistry("fake", {}), ai_settings)
        await empty.generate(QUESTION, CALLER, never, admit)

    assert await spent(limits) == 0


# ---------- the price ----------


@pytest.mark.parametrize(("tokens", "price"), [(30, 30), (None, 0)])
async def test_reported_tokens_replace_the_reserved_ones(
    inference: InferenceService,
    limits: LimitService,
    chat_ai: FakeAI,
    ai_settings: AISettings,
    tokens: int | None,
    price: int,
) -> None:
    chat_ai.tokens = tokens
    reserved: list[int] = []

    async def look() -> None:
        reserved.append(await spent(limits))

    chat_ai.during = look

    await inference.generate(QUESTION, CALLER, never, admit=look)

    assert reserved == [QUESTION.estimated_tokens + ai_settings.max_answer_tokens] * 2
    assert await spent(limits) == price


async def test_failed_answer_costs_what_the_provider_charged(
    inference: InferenceService, limits: LimitService, chat_ai: FakeAI
) -> None:
    chat_ai.error = ModelRefusedError("no", tokens=7)

    with pytest.raises(ModelRefusedError):
        await inference.generate(QUESTION, CALLER, never, anyone)

    assert await spent(limits) == 7


async def test_free_model_is_not_charged_for_the_tokens_it_reports(
    inference: InferenceService, limits: LimitService, chat_ai: FakeAI
) -> None:
    chat_ai.is_free, chat_ai.tokens = True, 7

    response = await inference.generate(QUESTION, CALLER, never, anyone)

    assert response.completion.usage == TokenUsage(0, 7)
    assert await spent(limits) == 0


@pytest.mark.parametrize(
    ("setting", "error"), [("tokens_per_day", TokenBudgetError), ("total_tokens_per_day", ServiceBudgetError)]
)
async def test_request_over_a_budget_reaches_neither_the_limits_of_the_caller_nor_the_model(
    inference: InferenceService,
    limits: LimitService,
    limit_settings: LimitSettings,
    chat_ai: FakeAI,
    setting: str,
    error: type[Exception],
) -> None:
    setattr(limit_settings, setting, 7)
    chat_ai.tokens = 7
    await inference.generate(QUESTION, CALLER, never, anyone)

    async def admit() -> None:
        pytest.fail("The request must not get this far")

    with pytest.raises(error):
        await inference.generate(QUESTION, CALLER, never, admit)

    assert len(chat_ai.requests) == 1
    assert await spent(limits) == 7


async def test_request_the_caller_does_not_admit_gives_the_tokens_back(
    inference: InferenceService, limits: LimitService, chat_ai: FakeAI
) -> None:
    refusal = TooManyRequestsError("Too many", 5)

    async def refuse() -> None:
        raise refusal

    with pytest.raises(TooManyRequestsError) as caught:
        await inference.generate(QUESTION, CALLER, never, refuse)

    assert caught.value is refusal
    assert chat_ai.requests == []
    assert await spent(limits) == 0


# ---------- stopping ----------


@pytest.fixture
def cancelled(chat_ai: FakeAI) -> asyncio.Event:
    """Make the model write forever; the event is set when it is cancelled."""
    event = asyncio.Event()

    async def hang() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            event.set()
            raise

    chat_ai.during = hang
    return event


async def test_stopped_request_cancels_the_model_and_costs_what_was_written(
    inference: InferenceService, limits: LimitService, cancelled: asyncio.Event
) -> None:
    async def soon() -> None:
        await asyncio.sleep(0.05)

    with pytest.raises(ClientClosedRequestError):
        await inference.generate(QUESTION, CALLER, soon, anyone)

    assert cancelled.is_set()
    assert QUESTION.estimated_tokens < await spent(limits) < 1000


async def test_model_that_takes_too_long_is_cancelled_and_costs_what_was_written(
    inference: InferenceService, limits: LimitService, ai_settings: AISettings, cancelled: asyncio.Event
) -> None:
    ai_settings.answer_timeout = 0.05

    with pytest.raises(ModelUnavailableError):
        await inference.generate(QUESTION, CALLER, never, anyone)

    assert cancelled.is_set()
    assert QUESTION.estimated_tokens < await spent(limits) < 1000


# ---------- the database connection ----------


@pytest.mark.parametrize("free", [False, True])
async def test_no_connection_is_held_while_the_model_writes(
    inference: InferenceService, session: AsyncSession, chat_ai: FakeAI, free: bool
) -> None:
    chat_ai.is_free = free
    held: list[bool] = []

    async def look() -> None:
        held.append(session.in_transaction())

    chat_ai.during = look

    await inference.generate(QUESTION, CALLER, never, anyone)

    assert held == [False]
