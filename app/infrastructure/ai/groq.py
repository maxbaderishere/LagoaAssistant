"""Client of models hosted on Groq."""

from http import HTTPStatus
from typing import Any

import groq
import httpx
from groq.types import CompletionUsage

from app.core.exceptions import ModelQuotaError, ModelUnavailableError
from app.gateway.types import Completion, InferenceRequest, TokenUsage
from app.infrastructure.ai.client import AIClient
from app.infrastructure.ai.openai_format import openai_messages


class GroqClient(AIClient):
    """AI client backed by the Groq API."""

    def __init__(
        self,
        api_key: str,
        model: str,
        max_tokens: int,
        timeout: float,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Create the client.

        Args:
            api_key: Groq API key.
            model: Name of the model.
            max_tokens: Longest answer, reasoning included.
            timeout: Seconds to wait for an answer.
            http_client: HTTP client to use instead of the SDK's own.
        """
        self._client = groq.AsyncGroq(api_key=api_key, timeout=timeout, http_client=http_client)
        self._model = model
        self._max_tokens = max_tokens

    async def _complete(self, request: InferenceRequest) -> Completion:
        messages: list[Any] = openai_messages(request)
        try:
            response = await self._client.chat.completions.create(
                model=self._model, messages=messages, max_completion_tokens=self._max_tokens
            )
        except groq.RateLimitError as error:
            raise ModelQuotaError(
                "Groq's request quota is used up, try later or pick another model"
            ) from error
        except groq.APIStatusError as error:
            if error.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE:
                # Groq weighs one request, its longest answer included, against the tokens of a minute
                raise ModelQuotaError("The conversation is too long for Groq's limit on tokens") from error
            raise ModelUnavailableError("Groq could not answer") from error
        except groq.APIError as error:
            raise ModelUnavailableError("Groq could not answer") from error
        choice = response.choices[0]
        return Completion(
            text=choice.message.content or "",
            finish_reason="length" if choice.finish_reason == "length" else "stop",
            usage=_usage(response.usage) if response.usage else None,
        )

    async def close(self) -> None:
        await self._client.close()


def _usage(usage: CompletionUsage) -> TokenUsage:
    """Split the total, which is what Groq charges for."""
    return TokenUsage(usage.prompt_tokens, usage.total_tokens - usage.prompt_tokens)
