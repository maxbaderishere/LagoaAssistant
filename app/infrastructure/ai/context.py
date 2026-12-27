"""The conversation context sent to a model, in a provider-neutral form."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal, Self

SUMMARY_INSTRUCTION = """\
Summary of the earlier part of this conversation, for your reference. \
Answer in the language of the user's messages.

{summary}"""


@dataclass(frozen=True, slots=True)
class Turn:
    """One message of the conversation."""

    role: Literal["user", "assistant"]
    text: str


@dataclass(frozen=True, slots=True)
class Context:
    """Everything a model needs to answer.

    Clients only translate it into their API's format: role names and where the
    system text goes differ between providers, the content does not.

    Attributes:
        turns: The conversation, oldest first, ending with the new prompt.
        system: Instruction for the model, or None if there is none.
    """

    turns: tuple[Turn, ...]
    system: str | None = None

    @classmethod
    def build(cls, prompt: str, history: Iterable[tuple[str, str]] = (), summary: str = "") -> Self:
        """Combine the summary of older messages, the recent ones and the new prompt.

        Args:
            prompt: The new question.
            history: Recent questions with their answers, oldest first.
            summary: Summary of the messages before them; empty if there is none.
        """
        turns: list[Turn] = []
        for question, answer in history:
            turns += [Turn("user", question), Turn("assistant", answer)]
        turns.append(Turn("user", prompt))
        return cls(tuple(turns), SUMMARY_INSTRUCTION.format(summary=summary) if summary else None)

    @property
    def estimated_tokens(self) -> int:
        """Roughly how many tokens the context has: 3 characters each, on the safe side for most languages."""
        return (len(self.system or "") + sum(len(turn.text) for turn in self.turns)) // 3 + 1

    def as_openai_messages(self) -> list[dict[str, str]]:
        """Return the context in the OpenAI chat format, which Groq and Ollama follow."""
        system = [{"role": "system", "content": self.system}] if self.system else []
        return system + [{"role": turn.role, "content": turn.text} for turn in self.turns]
