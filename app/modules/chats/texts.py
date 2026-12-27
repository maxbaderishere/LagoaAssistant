"""The text of a model's answer, made fit to show and to save."""

import re

from app.core.exceptions import EmptyAnswerError
from app.gateway.types import Completion, InferenceRequest, UserMessage
from app.infrastructure.ai.client import AIClient

# Only at the start: an answer may mention the tag in the middle of its text.
# Reasoning cut off by the token limit has no closing tag and leaves no answer.
_REASONING = re.compile(r"\A\s*<think>.*?(?:</think>|\Z)", re.DOTALL | re.IGNORECASE)


async def ask_helper(client: AIClient, prompt: str) -> str:
    """Return the text a model answers to a single prompt.

    Raises:
        ModelError: The model did not give a usable answer.
    """
    return answer_text(await client.generate(InferenceRequest((UserMessage(prompt),))))


def answer_text(completion: Completion) -> str:
    """Return the answer without its reasoning.

    Raises:
        EmptyAnswerError: Nothing is left. The error carries no tokens: the completion told them already.
    """
    text = clean_answer(completion.text)
    if not text:
        raise EmptyAnswerError("The model returned an empty answer")
    return text


def clean_answer(text: str) -> str:
    """Remove the reasoning some models put before the answer, and what the database cannot store."""
    storable = text.replace("\0", "").encode(errors="replace").decode()
    return _REASONING.sub("", storable).strip()
