"""Client of models running locally in Ollama, so Lagoa works without internet."""

import httpx

from app.core.exceptions import ModelUnavailableError
from app.gateway.types import Completion, InferenceRequest, TokenUsage
from app.infrastructure.ai.client import AIClient
from app.infrastructure.ai.openai_format import openai_messages

_LIST_TIMEOUT = 2.0
"""Seconds to wait for the list of models: Ollama is close by or does not run."""


class OllamaClient(AIClient):
    """AI client backed by an Ollama server. Its tokens cost nothing."""

    is_free = True

    def __init__(
        self,
        base_url: str,
        model: str,
        max_tokens: int,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Create the client.

        Args:
            base_url: Address of the Ollama server.
            model: Name of a model pulled into Ollama.
            max_tokens: Longest answer.
            timeout: Seconds to wait for an answer.
            transport: HTTP transport to use instead of the network.
        """
        self._http = httpx.AsyncClient(base_url=base_url, timeout=timeout, transport=transport)
        self._model = model
        self._max_tokens = max_tokens

    async def _complete(self, request: InferenceRequest) -> Completion:
        body = {
            "model": self._model,
            "messages": openai_messages(request),
            "stream": False,
            "think": False,
            "options": {"num_predict": self._max_tokens},
        }
        try:
            response = await self._http.post("/api/chat", json=body)
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise ModelUnavailableError("Ollama could not answer") from error
        answer = response.json()
        read, written = answer.get("prompt_eval_count"), answer.get("eval_count")
        return Completion(
            text=answer["message"]["content"] or "",
            finish_reason="length" if answer.get("done_reason") == "length" else "stop",
            # Ollama leaves out a number it does not have, such as that of a prompt it has cached
            usage=None if read is None or written is None else TokenUsage(read, written),
        )

    async def close(self) -> None:
        await self._http.aclose()


async def list_local_models(
    base_url: str, transport: httpx.AsyncBaseTransport | None = None
) -> frozenset[str]:
    """Return the names of the models pulled into Ollama; none if it does not run or is something else."""
    async with httpx.AsyncClient(base_url=base_url, timeout=_LIST_TIMEOUT, transport=transport) as http:
        try:
            response = await http.get("/api/tags")
            response.raise_for_status()
            return frozenset(model["name"] for model in response.json()["models"])
        except httpx.HTTPError, ValueError, LookupError, TypeError:
            return frozenset()
