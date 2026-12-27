"""Quick replies: when they are asked for and how the model's reply becomes buttons."""

import pytest

from app.core.exceptions import ModelUnavailableError
from app.modules.chats.replies import (
    MAX_REPLIES,
    REPLY_MAX_LENGTH,
    asks_question,
    parse_replies,
    suggest_replies,
)
from tests.fakes import FakeAI


@pytest.mark.parametrize(
    ("raw", "replies"),
    [
        ("Yes\nNo\nMaybe", ["Yes", "No", "Maybe"]),
        ("Yes\n\n  \nNo\n", ["Yes", "No"]),
        ("- Yes\n* No\n• Maybe", ["Yes", "No", "Maybe"]),
        ("1. Yes\n2) No\n3.Maybe", ["Yes", "No", "Maybe"]),
        ("**Yes**\n`No`", ["Yes", "No"]),
        ('"Да".\n«Нет».\n„Vielleicht“', ["Да", "Нет", "Vielleicht"]),
        ('1. "Да".\n2. "Нет".', ["Да", "Нет"]),
        ('"Да."\n«Нет.».', ["Да", "Нет"]),
        ("Не знаю...", ["Не знаю"]),
        ("да\nнет", ["Да", "Нет"]),
        ("Tell   me\tmore", ["Tell me more"]),
        ("Really?\nWow!", ["Really?", "Wow!"]),
    ],
)
def test_each_line_becomes_a_clean_reply(raw: str, replies: list[str]) -> None:
    assert parse_replies(raw) == replies


@pytest.mark.parametrize(
    "reply", ["1.5 часа", "-5 градусов", "10.5", "1,5 часа", "2 часа", "3D", "В 10:30", "Python 3.14"]
)
@pytest.mark.parametrize("raw", ["{}", "{}\nНет", "- {}\n- Нет", "1. {}\n2. Нет"])
def test_numbers_are_not_mistaken_for_list_markers(raw: str, reply: str) -> None:
    assert parse_replies(raw.format(reply))[0] == reply


@pytest.mark.parametrize(
    ("raw", "replies"),
    [
        ("Sim, Não, Talvez", ["Sim", "Não", "Talvez"]),
        ("Sim; Não", ["Sim", "Não"]),
        ("Sim,Não", ["Sim", "Não"]),
        ("1,5 часа, 2 часа", ["1,5 часа", "2 часа"]),
        ("\nSim, Não\n", ["Sim", "Não"]),
        ("Sim,", ["Sim"]),
    ],
)
def test_the_only_line_is_split(raw: str, replies: list[str]) -> None:
    assert parse_replies(raw) == replies


def test_a_line_among_several_is_not_split() -> None:
    assert parse_replies("Sim, por favor\nNão") == ["Sim, por favor", "Não"]


@pytest.mark.parametrize("raw", ["", " \n ", '""', "- ", "...", ", ;"])
def test_nothing_usable_gives_no_replies(raw: str) -> None:
    assert parse_replies(raw) == []


def test_repeated_replies_are_dropped_whatever_their_case() -> None:
    assert parse_replies("Yes\nyes.\n- YES\nNo") == ["Yes", "No"]


def test_there_are_no_more_replies_than_buttons() -> None:
    assert parse_replies("a\nb\nc\nd") == ["A", "B", "C"]
    assert MAX_REPLIES == 3


def test_reply_too_long_for_a_button_is_skipped() -> None:
    longest = "X" * REPLY_MAX_LENGTH
    assert parse_replies(f"{longest}X\n{longest}\nNo") == [longest, "No"]


@pytest.mark.parametrize(
    ("answer", "asks"),
    [
        ("Shall I go on?", True),
        ("Shall I go on? Just say so.", True),
        ("Done.", False),
        ("", False),
        ("Why? " + "x" * 600, False),
        ("?" + "x" * 599, True),
        ("?" + "x" * 599 + " \n" * 50, True),
    ],
)
def test_only_the_end_of_the_answer_is_searched_for_a_question(answer: str, asks: bool) -> None:
    assert asks_question(answer) is asks


async def test_suggest_replies_parses_the_reply_of_the_model() -> None:
    assert await suggest_replies(FakeAI("1. Yes\n2. No"), "Go on?") == ["Yes", "No"]


async def test_suggest_replies_shows_the_model_only_the_end_of_the_answer() -> None:
    ai = FakeAI()

    await suggest_replies(ai, "ъ" * 700 + "{Go} on?")

    [message] = ai.requests[0].messages
    assert message.text.endswith("{Go} on?")
    assert message.text.count("ъ") == 600 - len("{Go} on?")


async def test_suggest_replies_passes_on_the_error_of_the_model() -> None:
    ai = FakeAI()
    ai.error = ModelUnavailableError("down")

    with pytest.raises(ModelUnavailableError):
        await suggest_replies(ai, "Go on?")
