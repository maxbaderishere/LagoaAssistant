"""Client of Anthropic's Claude models."""

from typing import TYPE_CHECKING

import anthropic

from app.core.exceptions import ModelQuotaError, ModelRefusedError, ModelUnavailableError
from app.gateway.types import Completion, InferenceRequest, TokenUsage, UserMessage
from app.infrastructure.ai.client import AIClient

if TYPE_CHECKING:
    import httpx2  # what the SDK uses instead of httpx

# The limit of the request and that of the model itself
_CUT = frozenset({"max_tokens", "model_context_window_exceeded"})


class ClaudeClient(AIClient):
    """AI client backed by the Anthropic API."""

    def __init__(
        self,
        api_key: str,
        model: str,
        max_tokens: int,
        timeout: float,
        http_client: httpx2.AsyncClient | None = None,
    ) -> None:
        """Create the client.

        Args:
            api_key: Anthropic API key.
            model: Name of the model.
            max_tokens: Longest answer, thinking included.
            timeout: Seconds to wait for an answer.
            http_client: HTTP client to use instead of the SDK's own.
        """
        self._client = anthropic.AsyncAnthropic(api_key=api_key, timeout=timeout, http_client=http_client)
        self._model = model
        self._max_tokens = max_tokens

    async def _complete(self, request: InferenceRequest) -> Completion:
        try:
            response = await self._client.beta.messages.create(
                model=self._model,
                max_tokens=self._max_tokens,
                messages=[
                    {
                        "role": "user" if isinstance(message, UserMessage) else "assistant",
                        "content": message.text,
                    }
                    for message in request.messages
                ],
                system=request.instructions or anthropic.omit,
                output_config={"effort": "medium"},
                # A request declined for safety reasons is retried by the API on a fallback model
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.RateLimitError as error:
            raise ModelQuotaError(
                "Claude's request quota is used up, try later or pick another model"
            ) from error
        except anthropic.APIError as error:
            raise ModelUnavailableError("Claude could not answer") from error

        usage = TokenUsage(response.usage.input_tokens, response.usage.output_tokens)
        if response.stop_reason == "refusal":
            raise ModelRefusedError("Claude declined to answer", tokens=usage.total_tokens)
        return Completion(
            text="".join(block.text for block in response.content if block.type == "text"),
            finish_reason="length" if response.stop_reason in _CUT else "stop",
            usage=usage,
        )

    async def close(self) -> None:
        await self._client.close()
