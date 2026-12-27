import pytest

from app.modules.chats.memory import write_summary
from app.modules.chats.models import MessageModel
from tests.fakes import FakeAI


@pytest.mark.parametrize(
    ("summary", "shown"), [("", "(empty so far)"), ("The user is {Max}", "The user is {Max}")]
)
async def test_summary_is_made_from_the_previous_one_and_the_messages(summary: str, shown: str) -> None:
    ai = FakeAI("New summary")
    messages = [MessageModel(prompt="q1", response="{a1}"), MessageModel(prompt="q2", response="a2")]

    assert await write_summary(ai, summary, messages) == "New summary"

    [turn] = ai.contexts[0].turns
    assert f"Current summary:\n{shown}\n" in turn.text
    assert turn.text.endswith("User: q1\nAssistant: {a1}\nUser: q2\nAssistant: a2")


async def test_summary_is_made_from_the_beginning_of_long_messages() -> None:
    ai = FakeAI()

    await write_summary(ai, "", [MessageModel(prompt="й" * 2001, response="ы" * 2001)])

    request = ai.contexts[0].turns[0].text
    assert request.count("й") == 2000
    assert request.count("ы") == 2000
