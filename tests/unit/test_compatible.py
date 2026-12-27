"""Exercise the wire format without contacting a provider."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing, asynccontextmanager
from typing import Any

import httpx
import pytest

from app.providers.compatible import CompatibleProvider, ProviderError

USAGE = {"prompt_tokens": 17, "completion_tokens": 11, "total_tokens": 28}
CALL = {
    "id": "call_1",
    "type": "function",
    "function": {"name": "version", "arguments": '{ "project": "Lagoa" }'},
}
FINISH = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}


@asynccontextmanager
async def provider(
    handler: Callable[[httpx.Request], httpx.Response], key: str | None = None
) -> AsyncIterator[CompatibleProvider]:
    client = CompatibleProvider(
        "https://provider.example/openai/v1/", key, "private", 12, transport=httpx.MockTransport(handler)
    )
    try:
        yield client
    finally:
        await client.close()


@pytest.mark.parametrize("key", [None, "secret"])
async def test_tool_round_trip(key: str | None) -> None:
    request_body = {
        "model": "public",
        "messages": [{"role": "user", "content": "version?"}],
        "max_completion_tokens": 40,
        "tool_choice": "auto",
        "tools": [{"type": "function", "function": {"name": "version"}}],
    }
    message = {"role": "assistant", "content": None, "tool_calls": [CALL]}

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url == "https://provider.example/openai/v1/chat/completions"
        assert request.method == "POST"
        assert request.headers.get("Authorization") == ("Bearer secret" if key else None)
        assert request.extensions["timeout"]["read"] == 12
        expected = {**request_body, "model": "private"}
        if key is None:
            expected["max_tokens"] = expected.pop("max_completion_tokens")
        assert json.loads(request.content) == expected
        return httpx.Response(
            200,
            json={
                "model": "private",
                "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls"}],
                "usage": USAGE,
                "internal": "secret",
            },
        )

    async with provider(reply, key) as client:
        result = await client.generate(request_body)
    assert result["choices"][0]["message"] == message
    assert result["usage"] == USAGE
    assert "internal" not in result
    assert request_body["model"] == "public"


def event(chunk: dict[str, Any]) -> str:
    return f"data: {json.dumps(chunk, ensure_ascii=False)}\r\n\r\n"


class Body(httpx.AsyncByteStream):
    def __init__(self, data: str) -> None:
        self.data = data.encode()
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for offset in range(0, len(self.data), 3):
            yield self.data[offset : offset + 3]

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.parametrize("key", [None, "secret"])
async def test_stream_fragments_and_usage(key: str | None) -> None:
    first = {"index": 0, **CALL, "function": {"name": "version", "arguments": '{ "project": '}}
    second = {"index": 0, "function": {"arguments": '"Лагоа" }'}}
    chunks: list[dict[str, Any]] = [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [first]}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [second]}}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
    ]
    if key:
        chunks[-1]["x_groq"] = {"usage": USAGE}
    else:
        chunks.append({"choices": [], "usage": USAGE})
    body = Body(": ping\r\n\r\n" + "".join(map(event, chunks)) + "data: [DONE]\n\n")

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.headers["Accept"] == "text/event-stream"
        assert json.loads(request.content)["stream_options"] == {"include_usage": True}
        return httpx.Response(200, stream=body)

    async with provider(reply, key) as client:
        payload = {"stream": True, "stream_options": {"include_usage": True}}
        result = [chunk async for chunk in client.stream(payload)]
    assert body.closed
    assert result[:2] == chunks[:2]
    assert result[-1]["usage"] == USAGE
    assert "x_groq" not in result[-1]


@pytest.mark.parametrize(
    ("upstream", "status", "delay"),
    [
        (400, 400, None),
        (401, 502, None),
        (413, 413, None),
        (429, 429, "12"),
        (429, 429, None),
        (503, 503, None),
        (504, 504, None),
        (httpx.ReadTimeout, 504, None),
        (httpx.ConnectError, 503, None),
        (httpx.ReadError, 502, None),
    ],
)
async def test_safe_errors(upstream: int | type[httpx.HTTPError], status: int, delay: str | None) -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        if isinstance(upstream, int):
            return httpx.Response(upstream, text="secret", headers={"Retry-After": delay or "secret"})
        raise upstream("secret")

    async with provider(reply) as client:
        with pytest.raises(ProviderError) as caught:
            await client.generate({})
        assert caught.value.status == status
        assert caught.value.retry_after == delay
        assert "secret" not in str(caught.value)


@pytest.mark.parametrize(
    "data",
    [
        "data: [DONE]\n\n",
        "data: not json\n\n",
        'data: {"error":{"message":"secret"}}\n\n',
        event({"choices": [{"delta": {"content": "incomplete"}}]}) + "data: [DONE]\n\n",
        event(FINISH),
        event(FINISH) * 2 + "data: [DONE]\n\n",
        event({"choices": [], "usage": USAGE}),
        event({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}),
        event({"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {}}]}}]}),
        event(
            {
                "choices": [
                    {"delta": {"tool_calls": [{"index": 0, **CALL}, {"index": 0, **CALL, "id": "other"}]}}
                ]
            }
        ),
    ],
)
async def test_interrupted_or_invalid_stream(data: str) -> None:
    body = Body(data)
    async with provider(lambda _: httpx.Response(200, stream=body)) as client:
        with pytest.raises(ProviderError) as caught:
            async for _ in client.stream({"stream": True}):
                pass
        assert caught.value.status == 502
        assert body.closed


@pytest.mark.parametrize(
    "choice",
    [
        {},
        {"message": {"role": "assistant", "content": None}, "finish_reason": "stop"},
        {"message": {"role": "assistant", "content": "text"}, "finish_reason": "tool_calls"},
        {"message": {"role": "assistant", "tool_calls": [{}]}, "finish_reason": "tool_calls"},
    ],
)
async def test_invalid_completion(choice: dict[str, Any]) -> None:
    async with provider(lambda _: httpx.Response(200, json={"choices": [choice]})) as client:
        with pytest.raises(ProviderError) as caught:
            await client.generate({})
        assert caught.value.status == 502


async def test_cancellation_closes_response() -> None:
    started = asyncio.Event()

    class HangingBody(Body):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield self.data
            started.set()
            await asyncio.Event().wait()

    body = HangingBody(event({"choices": [{"delta": {"content": "partial"}}]}))
    async with provider(lambda _: httpx.Response(200, stream=body)) as client:
        async with aclosing(client.stream({"stream": True})) as stream:
            assert await anext(stream)
            task = asyncio.create_task(anext(stream))
            await asyncio.wait_for(started.wait(), timeout=2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert body.closed
