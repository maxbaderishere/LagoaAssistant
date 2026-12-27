"""One call to a model within the token budgets, whoever makes it."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.core.cancellation import StopSignal, run_until_stopped
from app.core.config import AISettings
from app.gateway.types import InferenceRequest, InferenceResponse
from app.infrastructure.ai.client import within
from app.infrastructure.ai.registry import ModelRegistry
from app.modules.limits.service import LimitService


@dataclass(frozen=True, slots=True)
class Caller:
    """Whose token budget pays for a request."""

    user_id: int


class InferenceService:
    """Asks a model and charges the caller for it.

    It opens no transaction that outlasts a step, so no database connection is
    held while the model writes, as long as the caller has ended its own.
    """

    def __init__(self, limits: LimitService, registry: ModelRegistry, settings: AISettings) -> None:
        self._limits = limits
        self._registry = registry
        self._settings = settings

    async def generate(
        self,
        request: InferenceRequest,
        caller: Caller,
        stopped: StopSignal,
        admit: Callable[[], Awaitable[None]],
    ) -> InferenceResponse:
        """Return the model's answer exactly as it was written, even if it is empty.

        Args:
            request: What to ask, and which model.
            caller: Who pays.
            stopped: Returns once nobody waits for the answer.
            admit: Applies the caller's own limits. Awaited when the tokens are reserved and the
                model is not asked yet; if it raises, the tokens are given back.

        Raises:
            UnknownModelError: There is no such model.
            NoModelsError: No model is available at all.
            TooManyRequestsError: The caller or the whole service is over its token budget.
            ModelError: The model did not answer.
            ClientClosedRequestError: The request was stopped.
        """
        model_id, client = self._registry.get(request.model)
        async with self._limits.metered(
            caller.user_id, client, self._settings.max_answer_tokens, request.estimated_tokens
        ) as metered:
            await admit()
            answering = run_until_stopped(metered.generate(request), stopped)
            completion = await within(self._settings.answer_timeout, answering)
        return InferenceResponse(model_id, completion)
