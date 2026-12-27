"""What every answer goes through, whichever model gave it, and the request the models are sent."""

import asyncio

import pytest

from app.core.exceptions import ModelRefusedError, ModelUnavailableError
from app.gateway.types import AssistantMessage, Completion, InferenceRequest, TokenUsage, UserMessage
from app.infrastructure.ai.client import AIClient, MeteredClient, within
from app.infrastructure.ai.openai_format import openai_messages
from tests.fakes import FakeAI

QUESTION = InferenceRequest((UserMessage("Hi"),))


# ---------- generate ----------


@pytest.mark.parametrize("text", ["<think>Hm</think> Hello\n", " \n", "", "Hel\0lo"])
async def test_generate_passes_the_answer_on_unchanged(text: str) -> None:
    completion = await FakeAI(text, 12).generate(QUESTION)

    assert completion == Completion(text, "stop", TokenUsage(0, 12))


async def test_client_without_connections_can_be_closed() -> None:
    class Offline(AIClient):
        async def _complete(self, request: InferenceRequest) -> Completion:
            return Completion(request.messages[-1].text, "stop", None)

    client = Offline()

    await client.close()

    assert (await client.generate(QUESTION)).text == "Hi"


# ---------- MeteredClient ----------


async def test_meter_adds_up_the_tokens() -> None:
    ai = FakeAI("Hello", 12)
    metered = MeteredClient(ai, 1000)

    answers = [await metered.generate(QUESTION) for _ in range(2)]

    assert answers == [Completion("Hello", "stop", TokenUsage(0, 12))] * 2
    assert metered.tokens == 24
    assert ai.requests == [QUESTION] * 2


async def test_meter_counts_a_refusal() -> None:
    ai = FakeAI("Hello", 12)
    metered = MeteredClient(ai, 1000)
    await metered.generate(QUESTION)
    ai.error = ModelRefusedError("No", tokens=5)

    with pytest.raises(ModelRefusedError):
        await metered.generate(QUESTION)

    assert metered.tokens == 17


async def test_meter_counts_an_empty_answer() -> None:
    metered = MeteredClient(FakeAI("", 12), 1000)

    await metered.generate(QUESTION)

    assert metered.tokens == 12


async def test_answer_without_usage_costs_nothing() -> None:
    metered = MeteredClient(FakeAI("Hello", None), 1000)

    assert (await metered.generate(QUESTION)).usage is None

    assert metered.tokens == 0


async def test_free_model_costs_nothing_whatever_it_reports() -> None:
    ai = FakeAI("Hello", 12)
    ai.is_free = True
    metered = MeteredClient(ai, 1000)

    assert (await metered.generate(QUESTION)).usage == TokenUsage(0, 12)
    ai.error = ModelRefusedError("No", tokens=5)
    with pytest.raises(ModelRefusedError):
        await metered.generate(QUESTION)

    assert metered.tokens == 0


# ---------- within ----------


async def test_within_returns_the_result() -> None:
    completion = await within(5, FakeAI("Hello").generate(QUESTION))

    assert completion == Completion("Hello", "stop", TokenUsage(0, 0))


async def test_within_cancels_the_work_when_the_time_is_up() -> None:
    cancelled = asyncio.Event()

    async def hang() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    with pytest.raises(ModelUnavailableError):
        await within(0.01, hang())

    assert cancelled.is_set()


async def test_within_passes_the_error_of_the_work() -> None:
    ai = FakeAI()
    ai.error = ModelRefusedError("No", tokens=5)

    with pytest.raises(ModelRefusedError) as caught:
        await within(5, ai.generate(QUESTION))

    assert caught.value is ai.error


@pytest.mark.parametrize("free", [False, True])
async def test_stopped_answer_costs_the_question_and_what_was_written(free: bool) -> None:
    ai = FakeAI()
    ai.is_free = free
    ai.during = lambda: asyncio.sleep(10)
    metered = MeteredClient(ai, 1000)

    with pytest.raises(ModelUnavailableError):
        await within(0.05, metered.generate(InferenceRequest((UserMessage("x" * 3000),))))

    if free:
        assert metered.tokens == 0
    else:
        assert 1000 < metered.tokens < 1200


# ---------- the request ----------


def test_openai_messages_start_with_the_instructions() -> None:
    request = InferenceRequest((UserMessage("Hi"), AssistantMessage("Hello")), "Be brief")

    assert openai_messages(request) == [
        {"role": "system", "content": "Be brief"},
        {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": "Hello"},
    ]


def test_openai_messages_without_instructions() -> None:
    assert openai_messages(QUESTION) == [{"role": "user", "content": "Hi"}]


def test_tokens_of_the_whole_request_are_estimated() -> None:
    messages = (UserMessage("x" * 30), AssistantMessage("x" * 30), UserMessage("x" * 30))

    assert InferenceRequest(messages, "x" * 300).estimated_tokens == 131
