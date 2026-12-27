"""Stand-ins for the AI models."""

from collections.abc import Awaitable, Callable

from app.gateway.types import Completion, InferenceRequest, TokenUsage
from app.infrastructure.ai.client import AIClient


class FakeAI(AIClient):
    """Answers as told and remembers what it was asked.

    Attributes:
        text: The answer.
        tokens: Tokens each answer costs; None if the provider does not tell.
        error: Raised instead of answering, if set.
        during: Awaited while the "model" is writing: what happens in the meantime.
        requests: Every request it was given, in order.
        closed: Whether ``close`` was called.
    """

    def __init__(self, text: str = "An answer.", tokens: int | None = 0) -> None:
        self.text = text
        self.tokens = tokens
        self.error: Exception | None = None
        self.during: Callable[[], Awaitable[object]] | None = None
        self.requests: list[InferenceRequest] = []
        self.closed = False

    async def _complete(self, request: InferenceRequest) -> Completion:
        self.requests.append(request)
        if self.during is not None:
            await self.during()
        if self.error is not None:
            raise self.error
        usage = None if self.tokens is None else TokenUsage(0, self.tokens)
        return Completion(self.text, "stop", usage)

    async def close(self) -> None:
        self.closed = True
