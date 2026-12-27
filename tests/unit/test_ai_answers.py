"""What every answer goes through, whichever model gave it, and the context the models are sent."""

import asyncio

import pytest

from app.core.exceptions import EmptyAnswerError, ModelRefusedError, ModelUnavailableError
from app.infrastructure.ai.client import AIClient, Completion, MeteredClient, clean_answer, within
from app.infrastructure.ai.context import Context, Turn
from tests.fakes import FakeAI

QUESTION = Context.build("Hi")


# ---------- clean_answer ----------


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        pytest.param("Hello", "Hello", id="plain"),
        pytest.param("  Hello\n\n", "Hello", id="spaces"),
        pytest.param("<think>Hm.\nWell.</think>\n\nHello", "Hello", id="reasoning"),
        pytest.param("\n <THINK>Hm</Think>Hello", "Hello", id="case-and-leading-space"),
        pytest.param("<think></think>Hello", "Hello", id="empty-reasoning"),
        pytest.param("<think>Hm, the token limit", "", id="cut-reasoning"),
        pytest.param("<think>a</think>One </think> two", "One </think> two", id="ends-at-the-first-tag"),
        pytest.param("Use <think>x</think> tags", "Use <think>x</think> tags", id="tag-inside-the-answer"),
        pytest.param("Hel\0lo\0", "Hello", id="nul"),
        pytest.param("\0 ", "", id="only-nul"),
        pytest.param("", "", id="empty"),
    ],
)
def test_clean_answer(raw: str, clean: str) -> None:
    assert clean_answer(raw) == clean


# ---------- generate ----------


async def test_generate_cleans_the_answer_and_keeps_the_tokens() -> None:
    assert await FakeAI("<think>Hm</think> Hello", 12).generate(QUESTION) == Completion("Hello", 12)


@pytest.mark.parametrize("text", ["", " \n", "<think>Hm, the token limit"])
async def test_generate_rejects_an_answer_without_text(text: str) -> None:
    with pytest.raises(EmptyAnswerError) as caught:
        await FakeAI(text, 12).generate(QUESTION)

    assert caught.value.tokens == 12


async def test_client_without_connections_can_be_closed() -> None:
    class Offline(AIClient):
        async def _complete(self, context: Context) -> Completion:
            return Completion(context.turns[-1].text)

    client = Offline()

    await client.close()

    assert (await client.generate(QUESTION)).text == "Hi"


# ---------- MeteredClient ----------


async def test_meter_adds_up_the_tokens() -> None:
    ai = FakeAI("Hello", 12)
    metered = MeteredClient(ai, 1000)

    answers = [await metered.generate(QUESTION) for _ in range(2)]

    assert answers == [Completion("Hello", 12)] * 2
    assert metered.tokens == 24
    assert ai.contexts == [QUESTION] * 2


async def test_meter_counts_a_refusal() -> None:
    ai = FakeAI("Hello", 12)
    metered = MeteredClient(ai, 1000)
    await metered.generate(QUESTION)
    ai.error = ModelRefusedError("No", tokens=5)

    with pytest.raises(ModelRefusedError):
        await metered.generate(QUESTION)

    assert metered.tokens == 17


async def test_meter_counts_an_empty_answer_once() -> None:
    metered = MeteredClient(FakeAI("", 12), 1000)

    with pytest.raises(EmptyAnswerError):
        await metered.generate(QUESTION)

    assert metered.tokens == 12


# ---------- within ----------


async def test_within_returns_the_result() -> None:
    assert await within(5, FakeAI("Hello").generate(QUESTION)) == Completion("Hello")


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


# ---------- Context ----------


def test_context_of_a_first_question() -> None:
    assert Context.build("Hi") == Context((Turn("user", "Hi"),), system=None)


def test_context_puts_the_history_before_the_prompt() -> None:
    context = Context.build("Three?", history=[("One?", "1"), ("Two?", "2")])

    assert context.turns == (
        Turn("user", "One?"),
        Turn("assistant", "1"),
        Turn("user", "Two?"),
        Turn("assistant", "2"),
        Turn("user", "Three?"),
    )


def test_context_takes_the_summary_literally() -> None:
    context = Context.build("Hi", summary="Uses {summary} and {0} in Python")

    assert context.system is not None
    assert context.system.endswith("\n\nUses {summary} and {0} in Python")


def test_openai_messages_start_with_the_system_text() -> None:
    context = Context((Turn("user", "Hi"), Turn("assistant", "Hello")), system="Be brief")

    assert context.as_openai_messages() == [
        {"role": "system", "content": "Be brief"},
        {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": "Hello"},
    ]


def test_openai_messages_without_system_text() -> None:
    assert QUESTION.as_openai_messages() == [{"role": "user", "content": "Hi"}]


def test_half_of_a_cut_emoji_is_replaced() -> None:
    assert clean_answer("Hi \ud83d") == "Hi ?"


@pytest.mark.parametrize("free", [False, True])
async def test_stopped_answer_costs_the_question_and_what_was_written(free: bool) -> None:
    ai = FakeAI()
    ai.is_free = free
    ai.during = lambda: asyncio.sleep(10)
    metered = MeteredClient(ai, 1000)

    with pytest.raises(ModelUnavailableError):
        await within(0.05, metered.generate(Context.build("x" * 3000)))

    if free:
        assert metered.tokens == 0
    else:
        assert 1000 < metered.tokens < 1200


def test_tokens_of_the_whole_context_are_estimated() -> None:
    context = Context.build("x" * 30, [("x" * 30, "x" * 30)], "x" * 300)

    assert 130 < context.estimated_tokens < 200
