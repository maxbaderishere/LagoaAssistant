"""Titles of new chats: what the model is asked and how its reply is cleaned."""

import pytest

from app.core.exceptions import ModelUnavailableError
from app.gateway.types import UserMessage
from app.modules.chats.titles import GENERATED_TITLE_MAX_LENGTH, clean_title, write_title
from tests.fakes import FakeAI


@pytest.mark.parametrize(
    ("raw", "title"),
    [
        ("My chat", "My chat"),
        ("My chat.", "My chat"),
        ("My chat!", "My chat"),
        ('"My chat"', "My chat"),
        ('"My chat".', "My chat"),
        ("«Мой чат».", "Мой чат"),
        ("„Mein Chat“", "Mein Chat"),
        ("  My \t chat  ", "My chat"),
        ("**My chat**", "My chat"),
        ("## My chat", "My chat"),
        ("`My chat`", "My chat"),
        ("Title: My chat", "My chat"),
        ("TITLE : My chat", "My chat"),
        ("**Title:** My chat", "My chat"),
        ("**Title: My chat**", "My chat"),
        ('Título: "Oi"', "Oi"),
        ("Titulo: Oi", "Oi"),
        ("Название: «Мой чат»", "Мой чат"),
        ("\n\n  \nMy chat\nIt is about chats.", "My chat"),
    ],
)
def test_clean_title_removes_decorations(raw: str, title: str) -> None:
    assert clean_title(raw) == title


@pytest.mark.parametrize(
    "title",
    [
        "Learning C#",
        "What is C++?",
        "Don't panic",
        "Subtitle: the basics",
        "Title deeds",
        "Python: первые шаги",
        ".NET basics",
        "Версия 1.5",
    ],
)
def test_clean_title_keeps_what_belongs_to_the_title(title: str) -> None:
    assert clean_title(title) == title


@pytest.mark.parametrize("raw", ["", "  \n ", '""', "***", "Title:"])
def test_clean_title_is_empty_when_there_is_nothing_usable(raw: str) -> None:
    assert clean_title(raw) == ""


def test_title_of_the_longest_length_is_not_cut() -> None:
    title = "x" * GENERATED_TITLE_MAX_LENGTH
    assert clean_title(title) == title


def test_long_title_is_cut_between_words() -> None:
    assert clean_title("longer " * 20) == " ".join(["longer"] * 8) + "…"


def test_long_title_of_one_word_is_cut_inside_it() -> None:
    assert clean_title("x" * 200) == "x" * GENERATED_TITLE_MAX_LENGTH + "…"


async def test_write_title_cleans_the_reply_of_the_model() -> None:
    assert await write_title(FakeAI('Title: "Greetings".'), "Hi!", "Hello!") == "Greetings"


async def test_write_title_shows_the_model_the_question_and_the_answer() -> None:
    ai = FakeAI()

    await write_title(ai, "What is {love}?", "Baby, don't hurt me")

    [request] = ai.requests
    assert request.instructions is None
    [message] = request.messages
    assert isinstance(message, UserMessage)
    assert "What is {love}?" in message.text
    assert "Baby, don't hurt me" in message.text


async def test_write_title_shows_only_the_beginning_of_long_texts() -> None:
    ai = FakeAI()

    await write_title(ai, "й" * 1001, "ы" * 1001)

    request = ai.requests[0].messages[0].text
    assert request.count("й") == 1000
    assert request.count("ы") == 1000


async def test_write_title_passes_on_the_error_of_the_model() -> None:
    ai = FakeAI()
    ai.error = ModelUnavailableError("down")

    with pytest.raises(ModelUnavailableError):
        await write_title(ai, "Hi!", "Hello!")
