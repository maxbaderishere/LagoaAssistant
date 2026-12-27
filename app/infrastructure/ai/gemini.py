"""Client of Google Gemini models."""

from http import HTTPStatus
from typing import Any

import httpx
from google import genai
from google.genai import errors, types

from app.core.exceptions import ModelQuotaError, ModelRefusedError, ModelUnavailableError
from app.gateway.types import Completion, InferenceRequest, TokenUsage, UserMessage
from app.infrastructure.ai.client import AIClient

_REFUSALS = frozenset(
    {
        types.FinishReason.SAFETY,
        types.FinishReason.PROHIBITED_CONTENT,
        types.FinishReason.BLOCKLIST,
        types.FinishReason.SPII,
        types.FinishReason.RECITATION,
    }
)
_CUT = frozenset({types.FinishReason.MAX_TOKENS, types.FinishReason.CONTINUATION})


class GeminiClient(AIClient):
    """AI client backed by the Google Gemini API."""

    def __init__(
        self,
        api_key: str,
        model: str,
        max_tokens: int,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Create the client.

        Args:
            api_key: Gemini API key.
            model: Name of the model.
            max_tokens: Longest answer, reasoning included.
            timeout: Seconds to wait for an answer.
            transport: HTTP transport to use instead of the network.
        """
        options = types.HttpOptions(
            timeout=int(timeout * 1000),
            async_client_args={"transport": transport} if transport else None,
        )
        self._client = genai.Client(api_key=api_key, http_options=options)
        self._model = model
        self._max_tokens = max_tokens

    async def _complete(self, request: InferenceRequest) -> Completion:
        # Gemini calls the assistant "model" and takes the instructions in the config
        contents: list[Any] = [
            {
                "role": "user" if isinstance(message, UserMessage) else "model",
                "parts": [{"text": message.text}],
            }
            for message in request.messages
        ]
        config = types.GenerateContentConfig(
            system_instruction=request.instructions, max_output_tokens=self._max_tokens
        )
        try:
            response = await self._client.aio.models.generate_content(
                model=self._model, contents=contents, config=config
            )
        except errors.APIError as error:
            if error.code == HTTPStatus.TOO_MANY_REQUESTS:
                raise ModelQuotaError(
                    "Gemini's request quota is used up, try later or pick another model"
                ) from error
            raise ModelUnavailableError("Gemini could not answer") from error
        except httpx.HTTPError as error:
            raise ModelUnavailableError("Gemini could not be reached") from error

        usage = _usage(response.usage_metadata)
        if _is_refusal(response):
            raise ModelRefusedError("Gemini declined to answer", tokens=usage.total_tokens if usage else 0)
        return Completion(
            text=response.text or "",
            finish_reason="length" if _finished(response, _CUT) else "stop",
            usage=usage,
        )

    async def close(self) -> None:
        await self._client.aio.aclose()


def _is_refusal(response: types.GenerateContentResponse) -> bool:
    """Whether the prompt or the answer was blocked."""
    if response.prompt_feedback and response.prompt_feedback.block_reason:
        return True
    return _finished(response, _REFUSALS)


def _finished(response: types.GenerateContentResponse, reasons: frozenset[types.FinishReason]) -> bool:
    """Whether the answer ended for one of the reasons."""
    return any(candidate.finish_reason in reasons for candidate in response.candidates or [])


def _usage(usage: types.GenerateContentResponseUsageMetadata | None) -> TokenUsage | None:
    """Split the total: it includes the thinking, which the number of the answer's tokens does not."""
    if usage is None or usage.total_token_count is None:
        return None
    read = usage.prompt_token_count or 0
    return TokenUsage(read, usage.total_token_count - read)
