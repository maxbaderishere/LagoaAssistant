"""Client of models running locally in Ollama, so Lagoa works without internet."""

import httpx

from app.core.exceptions import ModelUnavailableError
from app.infrastructure.ai.client import AIClient, Completion
from app.infrastructure.ai.context import Context

_LIST_TIMEOUT = 2.0
"""Seconds to wait for the list of models: Ollama is close by or does not run."""


class OllamaClient(AIClient):
    """AI client backed by an Ollama server. Its tokens cost nothing, so they are not counted."""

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

    async def _complete(self, context: Context) -> Completion:
        body = {
            "model": self._model,
            "messages": context.as_openai_messages(),
            "stream": False,
            "think": False,
            "options": {"num_predict": self._max_tokens},
        }
        try:
            response = await self._http.post("/api/chat", json=body)
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise ModelUnavailableError("Ollama could not answer") from error
        return Completion(text=response.json()["message"]["content"] or "")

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
