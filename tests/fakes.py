"""Stand-ins for the AI models."""

from collections.abc import Awaitable, Callable

from app.infrastructure.ai.client import AIClient, Completion
from app.infrastructure.ai.context import Context


class FakeAI(AIClient):
    """Answers as told and remembers what it was asked.

    Attributes:
        text: The answer.
        tokens: Tokens each answer costs.
        error: Raised instead of answering, if set.
        during: Awaited while the "model" is writing: what happens in the meantime.
        contexts: Every context it was given, in order.
        closed: Whether ``close`` was called.
    """

    def __init__(self, text: str = "An answer.", tokens: int = 0) -> None:
        self.text = text
        self.tokens = tokens
        self.error: Exception | None = None
        self.during: Callable[[], Awaitable[object]] | None = None
        self.contexts: list[Context] = []
        self.closed = False

    async def _complete(self, context: Context) -> Completion:
        self.contexts.append(context)
        if self.during is not None:
            await self.during()
        if self.error is not None:
            raise self.error
        return Completion(self.text, self.tokens)

    async def close(self) -> None:
        self.closed = True
