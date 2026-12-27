"""Chat Completions over HTTP for Groq and local Ollama."""

from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field


class ProviderError(Exception):
    """Safe error details for the gateway. Never include the upstream response body."""

    def __init__(self, status: int, code: str, retry_after: str | None = None) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.retry_after = retry_after


class _Model(BaseModel):
    model_config = ConfigDict(strict=True)


class _Usage(_Model):
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)


class _Function(_Model):
    name: str = Field(min_length=1)
    arguments: str


class _Call(_Model):
    id: str = Field(min_length=1)
    type: Literal["function"]
    function: _Function


class _Message(_Model):
    role: Literal["assistant"]
    content: str | None = None
    tool_calls: list[_Call] | None = None


class _Choice(_Model):
    index: Literal[0] = 0
    message: _Message
    finish_reason: Literal["stop", "length", "tool_calls", "content_filter"]


class _Completion(_Model):
    choices: list[_Choice] = Field(min_length=1, max_length=1)
    usage: _Usage | None = None


class _FunctionDelta(_Model):
    name: str | None = None
    arguments: str | None = None


class _CallDelta(_Model):
    index: int = Field(ge=0)
    id: str | None = Field(default=None, min_length=1)
    type: Literal["function"] | None = None
    function: _FunctionDelta


class _Delta(_Model):
    role: Literal["assistant"] | None = None
    content: str | None = None
    tool_calls: list[_CallDelta] | None = None


class _StreamChoice(_Model):
    index: Literal[0] = 0
    delta: _Delta
    finish_reason: Literal["stop", "length", "tool_calls", "content_filter"] | None = None

    def check_calls(self, call_ids: dict[int, str]) -> None:
        """Track call identities while leaving argument fragments untouched."""
        for call in self.delta.tool_calls or ():
            if call.index not in call_ids:
                if not call.id or not call.function.name or call.id in call_ids.values():
                    raise ProviderError(502, "provider_error")
                call_ids[call.index] = call.id
            elif call.id and call.id != call_ids[call.index]:
                raise ProviderError(502, "provider_error")
        if self.finish_reason == "tool_calls" and not call_ids:
            raise ProviderError(502, "provider_error")


class _GroqMetadata(_Model):
    usage: _Usage | None = None


class _Chunk(_Model):
    choices: list[_StreamChoice] = Field(max_length=1)
    usage: _Usage | None = None
    x_groq: _GroqMetadata | None = None


def _check_status(response: httpx.Response) -> None:
    if response.is_success:
        return
    if response.status_code == 429:
        delay = response.headers.get("Retry-After", "")
        raise ProviderError(429, "rate_limit_exceeded", delay if delay.isdecimal() else None)
    if response.status_code in (408, 504):
        raise ProviderError(504, "provider_timeout")
    if response.status_code == 503:
        raise ProviderError(503, "provider_unavailable")
    if response.status_code in (400, 422):
        raise ProviderError(400, "provider_rejected_request")
    if response.status_code == 413:
        raise ProviderError(413, "request_too_large")
    raise ProviderError(502, "provider_error")


async def _events(response: httpx.Response) -> AsyncIterator[str]:
    """HTTPX handles split UTF-8 characters and line endings. SSE joins data lines."""
    lines: list[str] = []
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            lines.append(line[5:].removeprefix(" "))
        elif not line and lines:
            yield "\n".join(lines)
            lines.clear()


class CompatibleProvider:
    """A configured model served under an OpenAI-compatible /v1 base URL."""

    def __init__(
        self,
        base_url: str,
        api_key: str | None,
        model: str,
        timeout: float,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._model = model
        self._local = api_key is None
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx.AsyncClient(
            base_url=base_url, headers=headers, timeout=timeout, transport=transport
        )

    @asynccontextmanager
    async def _request(self, payload: dict[str, Any]) -> AsyncIterator[httpx.Response]:
        body = {**payload, "model": self._model}
        if self._local and "max_completion_tokens" in body:
            body["max_tokens"] = body.pop("max_completion_tokens")
        accept = "text/event-stream" if body.get("stream") else "application/json"
        try:
            async with self._client.stream(
                "POST", "chat/completions", json=body, headers={"Accept": accept}
            ) as response:
                _check_status(response)
                yield response
        except httpx.TimeoutException:
            raise ProviderError(504, "provider_timeout") from None
        except httpx.ConnectError:
            raise ProviderError(503, "provider_unavailable") from None
        except httpx.HTTPError, ValueError:
            raise ProviderError(502, "provider_error") from None

    async def generate(self, payload: dict[str, Any]) -> dict[str, Any]:
        async with self._request(payload) as response:
            completion = _Completion.model_validate_json(await response.aread())
            choice = completion.choices[0]
            if not choice.message.tool_calls and (
                choice.finish_reason == "tool_calls" or not choice.message.content
            ):
                raise ProviderError(502, "provider_error")
            return completion.model_dump()

    async def stream(self, payload: dict[str, Any]) -> AsyncGenerator[dict[str, Any]]:
        finished = False
        call_ids: dict[int, str] = {}
        async with self._request(payload) as response:
            async for event in _events(response):
                if event == "[DONE]":
                    if finished:
                        return
                    break
                chunk = _Chunk.model_validate_json(event)
                if chunk.x_groq and chunk.x_groq.usage:
                    chunk.usage = chunk.x_groq.usage
                if chunk.choices:
                    if finished:
                        raise ProviderError(502, "provider_error")
                    choice = chunk.choices[0]
                    choice.check_calls(call_ids)
                    finished = choice.finish_reason is not None
                elif not finished or not chunk.usage:
                    raise ProviderError(502, "provider_error")
                yield chunk.model_dump(exclude={"x_groq"}, exclude_unset=True)
        raise ProviderError(502, "provider_error")

    async def close(self) -> None:
        await self._client.aclose()
