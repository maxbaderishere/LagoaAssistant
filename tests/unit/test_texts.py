"""The text of an answer that is shown and saved."""

import pytest

from app.core.exceptions import EmptyAnswerError
from app.gateway.types import Completion, InferenceRequest, TokenUsage, UserMessage
from app.modules.chats.texts import answer_text, ask_helper, clean_answer
from tests.fakes import FakeAI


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


def test_half_of_a_cut_emoji_is_replaced() -> None:
    assert clean_answer("Hi \ud83d") == "Hi ?"


def test_answer_text_is_clean() -> None:
    assert answer_text(Completion("<think>Hm</think> Hello", "stop", None)) == "Hello"


@pytest.mark.parametrize("text", ["", " \n", "<think>Hm, the token limit"])
def test_answer_without_text_is_an_error(text: str) -> None:
    with pytest.raises(EmptyAnswerError) as caught:
        answer_text(Completion(text, "length", TokenUsage(5, 7)))

    assert caught.value.tokens == 0


async def test_helper_gets_only_the_prompt_and_its_answer_is_cleaned() -> None:
    ai = FakeAI("<think>Hm</think> Hello")

    assert await ask_helper(ai, "Hi") == "Hello"

    assert ai.requests == [InferenceRequest((UserMessage("Hi"),))]


async def test_empty_answer_of_a_helper_is_an_error() -> None:
    with pytest.raises(EmptyAnswerError):
        await ask_helper(FakeAI(""), "Hi")
