"""Exercise the public profile through a real project, key, database and mocked HTTP provider."""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from starlette.types import Message

from app.api.openai.catalog import Route, coding_route
from app.core.config import AISettings
from app.infrastructure.ai.registry import ModelInfo, ModelRegistry
from app.providers.compatible import CompatibleProvider
from tests.fakes import FakeAI

URL = "/v1/chat/completions"
QUESTION = {"role": "user", "content": "Project version?"}
BODY = {"model": "coding", "messages": [QUESTION]}
USAGE = {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19}
CALL = {
    "type": "function",
    "id": "call_1",
    "function": {"name": "version", "arguments": '{ "repo": "Lagoa" }'},
}
MESSAGE = {"role": "assistant", "content": None, "tool_calls": [CALL]}


async def issue(client: httpx.AsyncClient, **grants: Any) -> dict[str, str]:
    project = await client.post("/api/projects", json={"name": "demo"})
    response = await client.post(
        f"/api/projects/{project.json()['id']}/keys", json={"name": "test", **grants}
    )
    return {"Authorization": "Bearer " + response.json()["secret"]}


@pytest.fixture
async def key(client: httpx.AsyncClient, ai_settings: AISettings) -> dict[str, str]:
    ai_settings.v1_model = "private"
    return await issue(client)


class Upstream:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.responses: list[httpx.Response] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.responses.pop(0)


@pytest.fixture
async def upstream(app: FastAPI, request: pytest.FixtureRequest) -> AsyncIterator[Upstream]:
    mock = Upstream()
    local = getattr(request, "param", False)
    provider = CompatibleProvider(
        "http://test/v1", None if local else "private-key", "private", 1, transport=httpx.MockTransport(mock)
    )
    app.state.coding = Route(provider, local)
    yield mock
    await provider.close()


@pytest.mark.parametrize("upstream", [True, False], indirect=True, ids=["ollama", "groq"])
async def test_tool_round_trip(
    client: httpx.AsyncClient, key: dict[str, str], upstream: Upstream, app: FastAPI
) -> None:
    first = {"choices": [{"message": MESSAGE, "finish_reason": "tool_calls"}], "usage": USAGE}
    chunks = [
        {"choices": [{"delta": {"role": "assistant", "content": "0.2.0"}, "finish_reason": None}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        {"choices": [], "usage": USAGE},
    ]
    upstream.responses = [
        httpx.Response(200, json=first),
        httpx.Response(200, text="".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"),
    ]
    catalog = await client.get("/v1/models", headers=key)
    assert [row["id"] for row in catalog.json()["data"]] == ["coding"]
    tools = [{"type": "function", "function": {"name": "version", "parameters": {"type": "object"}}}]
    start = await client.post(URL, headers=key, json={**BODY, "tools": tools})
    assert start.status_code == 200, start.text
    assert start.json()["model"] == "coding"
    assert start.json()["choices"][0]["message"] == MESSAGE
    result = {"role": "tool", "tool_call_id": "call_1", "content": "0.2.0"}
    messages = [QUESTION, MESSAGE, result]
    end = await client.post(
        URL,
        headers=key,
        json={**BODY, "messages": messages, "stream": True, "stream_options": {"include_usage": True}},
    )
    assert end.headers["x-request-id"] != start.headers["x-request-id"]
    assert end.text.endswith("data: [DONE]\n\n")
    events = [json.loads(line[6:]) for line in end.text.splitlines() if line and "[DONE]" not in line]
    assert len({e["id"] for e in events}) == 1
    assert events[0]["choices"][0]["delta"]["content"] == "0.2.0"
    assert events[1]["choices"][0]["finish_reason"] == "stop"
    assert events[2]["choices"] == [] and events[2]["usage"] == USAGE
    assert "private" not in end.text
    sent = json.loads(upstream.requests[1].content)
    assert sent["messages"][1]["tool_calls"] == [CALL]
    assert sent["messages"][2] == result
    assert sent["model"] == "private"
    assert upstream.requests[0].headers.get("authorization") != key["Authorization"]
    usage = (await client.get("/api/usage")).json()
    assert usage["tokens"]["used"] == (0 if app.state.coding.local else 38)
    assert usage["messages"]["used"] == 2
    assert (await client.get("/api/chats")).json() == []


async def test_denied_before_generation(
    client: httpx.AsyncClient, key: dict[str, str], upstream: Upstream, app: FastAPI
) -> None:
    denied = await issue(client, models=[])
    assert (await client.get("/v1/models", headers=denied)).json()["data"] == []
    chat_only = await issue(client, operations=["chat.completions"])
    assert (await client.get("/v1/models", headers=chat_only)).status_code == 403
    attempts: list[tuple[dict[str, str], dict[str, Any], int]] = [
        (denied, {}, 403),
        (await issue(client, operations=["models"]), {}, 403),
        (key, {"model": "private"}, 404),
        (key, {"seed": 2}, 400),
        (key, {"max_tokens": 999999}, 400),
        (key, {"messages": [{"role": "tool", "tool_call_id": "missing", "content": "x"}]}, 400),
        ({}, {}, 401),
    ]
    for headers, fields, status in attempts:
        response = await client.post(URL, json={**BODY, **fields}, headers=headers)
        assert response.status_code == status, response.text
        assert response.json()["error"]["code"]
        assert response.headers["x-request-id"]
    app.state.coding = None
    assert (await client.post(URL, json=BODY, headers=key)).status_code == 503
    assert (await client.delete("/api/projects/1/keys/1")).status_code == 204
    assert (await client.post(URL, json=BODY, headers=key)).status_code == 401
    assert not upstream.requests


async def test_framework_errors(anonymous: httpx.AsyncClient) -> None:
    assert (await anonymous.get("/v1/models")).status_code == 404
    for response, status in [
        (await anonymous.post(URL, content="x" * 1_000_001), 413),
        (await anonymous.get(URL), 405),
        (await anonymous.get("/v1/unknown"), 404),
    ]:
        assert response.status_code == status
        assert response.headers["x-request-id"]
        assert response.json()["error"]["code"]


async def test_stream_failure_before_and_after_first_event(
    client: httpx.AsyncClient, key: dict[str, str], upstream: Upstream
) -> None:
    upstream.responses = [
        httpx.Response(429, headers={"retry-after": "12"}),
        httpx.Response(200, text='data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'),
    ]
    body = {**BODY, "stream": True}
    refused = await client.post(URL, json=body, headers=key)
    assert refused.status_code == 429 and refused.headers["retry-after"] == "12"
    broken = await client.post(URL, json=body, headers=key)
    assert broken.status_code == 200
    assert "provider_error" in broken.text and "[DONE]" not in broken.text


async def test_routes(ai_settings: AISettings, registry: ModelRegistry) -> None:
    ai_settings.v1_model = "fake"
    ai_settings.groq_api_key = None
    assert coding_route(ai_settings, registry) is None
    registry.add_chat_model(ModelInfo("local", "Local", "ollama"), FakeAI())
    ai_settings.v1_model = "local"
    route = coding_route(ai_settings, registry)
    assert route and route.local
    await route.provider.close()


async def test_timeout(
    client: httpx.AsyncClient,
    key: dict[str, str],
    upstream: Upstream,
    ai_settings: AISettings,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def slow(payload: dict[str, Any]) -> dict[str, Any]:
        await asyncio.Event().wait()
        raise AssertionError

    monkeypatch.setattr(app.state.coding.provider, "generate", slow)
    ai_settings.answer_timeout = 0.01
    response = await client.post(URL, json=BODY, headers=key)
    assert response.status_code == 504


async def test_lifespan_with_coding(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, database_url: str, registry: ModelRegistry
) -> None:
    async def configured(settings: AISettings) -> ModelRegistry:
        return registry

    monkeypatch.setattr("main.create_registry", configured)
    monkeypatch.setenv("V1_MODEL", "fake")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("JWT_SECRET", "a" * 32)
    monkeypatch.setenv("GROQ_API_KEY", "key")
    async with app.router.lifespan_context(app):
        assert app.state.coding and not app.state.coding.local


@pytest.mark.parametrize("started", [True, False])
async def test_disconnect_releases_slot(
    client: httpx.AsyncClient,
    key: dict[str, str],
    upstream: Upstream,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    started: bool,
) -> None:
    closed = asyncio.Event()
    disconnect = asyncio.Event()
    sent = []

    async def slow(payload: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        try:
            if started:
                yield {"choices": [{"delta": {"content": "a"}}]}
            disconnect.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    monkeypatch.setattr(app.state.coding.provider, "stream", slow)
    headers = {**key, "Content-Type": "application/json"}
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "method": "POST",
        "path": URL,
        "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }
    body = [json.dumps({**BODY, "stream": True}).encode()]

    async def receive() -> dict[str, Any]:
        if body:
            return {"type": "http.request", "body": body.pop()}
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    async with asyncio.timeout(5):
        await app(scope, receive, send)
    assert closed.is_set()
    assert sent[0]["status"] == (200 if started else 499)
    assert (await client.get("/api/usage")).json()["tokens"]["used"] > 0
    upstream.responses.append(httpx.Response(503))
    assert (await client.post(URL, json=BODY, headers=key)).status_code == 503


async def test_stream_without_usage_and_deadline(
    client: httpx.AsyncClient,
    key: dict[str, str],
    upstream: Upstream,
    app: FastAPI,
    ai_settings: AISettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = {**BODY, "stream": True}
    upstream.responses.append(
        httpx.Response(
            200,
            text=(
                'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
            ),
        )
    )
    response = await client.post(URL, json=body, headers=key)
    assert response.text.count("data: ") == 2 and "[DONE]" in response.text

    async def stalled(payload: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        yield {"choices": [{"delta": {"content": "a"}}]}
        await asyncio.Event().wait()

    ai_settings.answer_timeout = 0.05
    monkeypatch.setattr(app.state.coding.provider, "stream", stalled)
    response = await client.post(URL, json=body, headers=key)
    assert "provider_timeout" in response.text and "[DONE]" not in response.text
