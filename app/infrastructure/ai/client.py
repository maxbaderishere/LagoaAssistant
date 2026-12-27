"""Interface of the AI clients and the meter of the tokens they spend."""

import asyncio
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable

from app.core.exceptions import ModelError, ModelUnavailableError
from app.gateway.types import Completion, InferenceRequest

TOKENS_PER_SECOND = 100
"""How fast a model is taken to write when the answer is stopped and its length is not known."""


class AIClient(ABC):
    """Sends a conversation to a model, nothing more.

    Subclasses implement ``_complete`` in the format of their provider and turn
    the provider's errors into ``ModelError``.

    Attributes:
        is_free: The tokens cost nothing, as those of a local model.
    """

    is_free: bool = False

    async def generate(self, request: InferenceRequest) -> Completion:
        """Return the model's answer exactly as it was written, even if it is empty.

        Raises:
            ModelError: The model did not answer, or not in a readable form.
        """
        try:
            completion = await self._complete(request)
            if not isinstance(completion.text, str):
                raise TypeError("The text of the answer is not a string")
        except (ValueError, LookupError, TypeError, AttributeError) as error:
            # Not JSON, or JSON of another shape: the SDKs do not check what the provider sent
            raise ModelUnavailableError("The model's answer could not be read") from error
        return completion

    async def close(self) -> None:
        """Close the connections of the client."""
        return None

    @abstractmethod
    async def _complete(self, request: InferenceRequest) -> Completion:
        """Send the request to the model and return its answer."""


class MeteredClient(AIClient):
    """Another client that adds up the tokens spent through it.

    Attributes:
        tokens: Tokens spent so far, those of failed and stopped answers included; none if they are free.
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

    async def _complete(self, request: InferenceRequest) -> Completion:
        started = time.monotonic()
        try:
            completion = await self._client.generate(request)
        except ModelError as error:
            self._add(error.tokens)
            raise
        except asyncio.CancelledError:
            # The provider charges for a stopped answer too, but does not tell how much
            written = int((time.monotonic() - started) * TOKENS_PER_SECOND)
            self._add(request.estimated_tokens + min(written, self._max_answer_tokens))
            raise
        if completion.usage is not None:
            self._add(completion.usage.total_tokens)
        return completion

    def _add(self, tokens: int) -> None:
        if not self.is_free:
            self.tokens += tokens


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
