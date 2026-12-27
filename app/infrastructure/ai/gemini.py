"""Client of Google Gemini models."""

from http import HTTPStatus
from typing import Any

import httpx
from google import genai
from google.genai import errors, types

from app.core.exceptions import ModelQuotaError, ModelRefusedError, ModelUnavailableError
from app.infrastructure.ai.client import AIClient, Completion
from app.infrastructure.ai.context import Context

_REFUSALS = frozenset(
    {
        types.FinishReason.SAFETY,
        types.FinishReason.PROHIBITED_CONTENT,
        types.FinishReason.BLOCKLIST,
        types.FinishReason.SPII,
        types.FinishReason.RECITATION,
    }
)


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

    async def _complete(self, context: Context) -> Completion:
        # Gemini calls the assistant "model" and takes the system text in the config
        contents: list[Any] = [
            {"role": "model" if turn.role == "assistant" else "user", "parts": [{"text": turn.text}]}
            for turn in context.turns
        ]
        config = types.GenerateContentConfig(
            system_instruction=context.system, max_output_tokens=self._max_tokens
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

        usage = response.usage_metadata
        tokens = (usage.total_token_count or 0) if usage else 0
        if _is_refusal(response):
            raise ModelRefusedError("Gemini declined to answer", tokens=tokens)
        return Completion(text=response.text or "", tokens=tokens)

    async def close(self) -> None:
        await self._client.aio.aclose()


def _is_refusal(response: types.GenerateContentResponse) -> bool:
    """Whether the prompt or the answer was blocked."""
    if response.prompt_feedback and response.prompt_feedback.block_reason:
        return True
    return any(candidate.finish_reason in _REFUSALS for candidate in response.candidates or [])
