"""Interface of the AI clients and what every answer goes through."""

import asyncio
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable
from dataclasses import dataclass, replace

from app.core.exceptions import EmptyAnswerError, ModelError, ModelUnavailableError
from app.infrastructure.ai.context import Context

# Only at the start: an answer may mention the tag in the middle of its text.
# Reasoning cut off by the token limit has no closing tag and leaves no answer.
_REASONING = re.compile(r"\A\s*<think>.*?(?:</think>|\Z)", re.DOTALL | re.IGNORECASE)

TOKENS_PER_SECOND = 100
"""How fast a model is taken to write when the answer is stopped and its length is not known."""


@dataclass(frozen=True, slots=True)
class Completion:
    """What a model answered.

    Attributes:
        text: The answer.
        tokens: Tokens the provider charges for, of the request and the answer; 0 for a local model.
    """

    text: str
    tokens: int = 0


class AIClient(ABC):
    """Sends a conversation to a model, nothing more.

    Subclasses implement ``_complete`` in the format of their provider and turn
    the provider's errors into ``ModelError``.

    Attributes:
        is_free: The tokens cost nothing, as those of a local model.
    """

    is_free: bool = False

    async def generate(self, context: Context) -> Completion:
        """Return the model's answer to the conversation, without its reasoning.

        Raises:
            ModelError: The model did not give a usable answer.
        """
        try:
            completion = await self._complete(context)
        except (ValueError, LookupError, TypeError, AttributeError) as error:
            # Not JSON, or JSON of another shape: the SDKs do not check what the provider sent
            raise ModelUnavailableError("The model's answer could not be read") from error
        text = clean_answer(completion.text)
        if not text:
            raise EmptyAnswerError("The model returned an empty answer", tokens=completion.tokens)
        return replace(completion, text=text)

    async def close(self) -> None:
        """Close the connections of the client."""
        return None

    @abstractmethod
    async def _complete(self, context: Context) -> Completion:
        """Send the context to the model and return its raw answer."""


class MeteredClient(AIClient):
    """Another client that adds up the tokens spent through it.

    Attributes:
        tokens: Tokens spent so far, those of failed and stopped answers included.
    """

    def __init__(self, client: AIClient, max_answer_tokens: int) -> None:
        """Wrap a client.

        Args:
            client: The model to ask.
            max_answer_tokens: Longest answer: a stopped one is never charged for more.
        """
        self._client = client
        self._max_answer_tokens = max_answer_tokens
        self.is_free = client.is_free
        self.tokens = 0

    async def _complete(self, context: Context) -> Completion:
        started = time.monotonic()
        try:
            completion = await self._client.generate(context)
        except ModelError as error:
            self.tokens += error.tokens
            raise
        except asyncio.CancelledError:
            # The provider charges for a stopped answer too, but does not tell how much
            if not self.is_free:
                written = int((time.monotonic() - started) * TOKENS_PER_SECOND)
                self.tokens += context.estimated_tokens + min(written, self._max_answer_tokens)
            raise
        self.tokens += completion.tokens
        return completion


async def within[T](seconds: float, work: Awaitable[T]) -> T:
    """Wait for a model's work, but no longer than this.

    The clients have timeouts too, but those start over with every retry.

    Raises:
        ModelUnavailableError: The time is up.
    """
    try:
        async with asyncio.timeout(seconds):
            return await work
    except TimeoutError as error:
        raise ModelUnavailableError("The model did not answer in time") from error


def clean_answer(text: str) -> str:
    """Remove the reasoning some models put before the answer, and what the database cannot store."""
    storable = text.replace("\0", "").encode(errors="replace").decode()
    return _REASONING.sub("", storable).strip()
