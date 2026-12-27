"""Clients of the AI providers: the real SDKs talk to a fake server, the network is never used."""

import json
from collections.abc import Callable
from typing import Any

import httpx
import httpx2
import pytest

from app.core.exceptions import (
    ModelError,
    ModelQuotaError,
    ModelRefusedError,
    ModelUnavailableError,
)
from app.gateway.types import (
    AssistantMessage,
    Completion,
    InferenceRequest,
    TokenUsage,
    UserMessage,
)
from app.infrastructure.ai.claude import ClaudeClient
from app.infrastructure.ai.client import AIClient
from app.infrastructure.ai.gemini import GeminiClient
from app.infrastructure.ai.groq import GroqClient
from app.infrastructure.ai.ollama import OllamaClient, list_local_models

QUESTION = InferenceRequest((UserMessage("Hi"),))
CONVERSATION = InferenceRequest(
    (UserMessage("Hi"), AssistantMessage("Hello"), UserMessage("Bye")), "Be brief"
)

type Json = dict[str, Any]


class Server:
    """Gives every request the same reply and remembers the requests.

    Attributes:
        failure: ``ConnectError`` or ``ReadTimeout`` to raise instead of replying.
        requests: The requests, in order.
        closed: Whether the client closed its connections.
    """

    def __init__(
        self, body: object = None, status: int = 200, raw: str | None = None, failure: str | None = None
    ) -> None:
        self.failure = failure
        self.requests: list[httpx.Request | httpx2.Request] = []
        self.closed = False
        self._status = status
        self._content = json.dumps(body) if raw is None else raw

    @property
    def sent(self) -> Any:
        """The JSON body of the only request."""
        (request,) = self.requests
        return json.loads(request.content)

    def transport(self) -> httpx.MockTransport:
        server = self

        class Transport(httpx.MockTransport):
            async def aclose(self) -> None:
                server.closed = True

        return Transport(lambda request: self._reply(httpx, request))

    def transport2(self) -> httpx2.MockTransport:
        server = self

        class Transport(httpx2.MockTransport):
            async def aclose(self) -> None:
                server.closed = True

        return Transport(lambda request: self._reply(httpx2, request))

    def _reply(self, library: Any, request: httpx.Request | httpx2.Request) -> Any:
        self.requests.append(request)
        if self.failure:
            raise getattr(library, self.failure)("failed", request=request)
        headers = {"content-type": "application/json", "x-should-retry": "false"}
        return library.Response(self._status, content=self._content, headers=headers)


def groq(server: Server) -> AIClient:
    return GroqClient("key", "some-model", 77, 5.0, httpx.AsyncClient(transport=server.transport()))


def gemini(server: Server) -> AIClient:
    return GeminiClient("key", "some-model", 77, 5.0, server.transport())


def claude(server: Server) -> AIClient:
    return ClaudeClient("key", "some-model", 77, 5.0, httpx2.AsyncClient(transport=server.transport2()))


def ollama(server: Server) -> AIClient:
    return OllamaClient("http://ollama:11434", "some-model", 77, 5.0, server.transport())


type Connect = Callable[[Server], AIClient]


def groq_answer(text: object, finish_reason: str = "stop") -> Json:
    message = {"role": "assistant", "content": text}
    return {
        "choices": [{"index": 0, "finish_reason": finish_reason, "message": message}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12},
    }


def gemini_answer(*parts: Json, finish_reason: str = "STOP") -> Json:
    return {
        "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": finish_reason}],
        "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 7, "totalTokenCount": 12},
    }


def claude_answer(*blocks: Json, stop_reason: str = "end_turn") -> Json:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "some-model",
        "content": blocks,
        "stop_reason": stop_reason,
        "usage": {"input_tokens": 5, "output_tokens": 7},
    }


def ollama_answer(text: object, done_reason: str = "stop") -> Json:
    message = {"role": "assistant", "content": text}
    return {
        "message": message,
        "done": True,
        "done_reason": done_reason,
        "prompt_eval_count": 5,
        "eval_count": 7,
    }


def claude_text(text: str) -> Json:
    return {"type": "text", "text": text}


ANSWERS = [
    pytest.param(groq, groq_answer("Hello"), id="groq"),
    pytest.param(gemini, gemini_answer({"text": "Hello"}), id="gemini"),
    pytest.param(claude, claude_answer(claude_text("Hello")), id="claude"),
    pytest.param(ollama, ollama_answer("Hello"), id="ollama"),
]

every_client = pytest.mark.parametrize("connect", [groq, gemini, claude, ollama])
cloud_client = pytest.mark.parametrize("connect", [groq, gemini, claude])


@pytest.fixture(autouse=True)
def _retry_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    for sdk in ("groq", "anthropic"):
        monkeypatch.setattr(f"{sdk}._base_client.BaseClient._calculate_retry_timeout", lambda *_, **__: 0.0)


# ---------- every provider ----------


@pytest.mark.parametrize(("connect", "body"), ANSWERS)
async def test_answer_is_returned(connect: Connect, body: Json) -> None:
    completion = await connect(Server(body)).generate(QUESTION)

    assert completion == Completion("Hello", "stop", TokenUsage(5, 7))


@pytest.mark.parametrize(
    ("connect", "body"),
    [
        pytest.param(groq, groq_answer("Hel", "length"), id="groq"),
        pytest.param(gemini, gemini_answer({"text": "Hel"}, finish_reason="MAX_TOKENS"), id="gemini"),
        pytest.param(
            gemini, gemini_answer({"text": "Hel"}, finish_reason="CONTINUATION"), id="gemini-continuation"
        ),
        pytest.param(claude, claude_answer(claude_text("Hel"), stop_reason="max_tokens"), id="claude"),
        pytest.param(
            claude,
            claude_answer(claude_text("Hel"), stop_reason="model_context_window_exceeded"),
            id="claude-context-window",
        ),
        pytest.param(ollama, ollama_answer("Hel", "length"), id="ollama"),
    ],
)
async def test_answer_cut_by_the_token_limit_is_returned(connect: Connect, body: Json) -> None:
    completion = await connect(Server(body)).generate(QUESTION)

    assert completion == Completion("Hel", "length", TokenUsage(5, 7))


@pytest.mark.parametrize(("connect", "body"), ANSWERS)
async def test_timeout_of_the_settings_is_used(connect: Connect, body: Json) -> None:
    server = Server(body)

    await connect(server).generate(QUESTION)

    assert server.requests[0].extensions["timeout"]["read"] == 5.0


@pytest.mark.parametrize(("connect", "body"), ANSWERS)
async def test_close_closes_the_connections(connect: Connect, body: Json) -> None:
    server = Server(body)
    client = connect(server)
    await client.generate(QUESTION)
    assert not server.closed

    await client.close()

    assert server.closed


@cloud_client
async def test_quota_of_the_provider_is_reported(connect: Connect) -> None:
    server = Server({"error": {"message": "slow down"}}, status=429)

    with pytest.raises(ModelQuotaError):
        await connect(server).generate(QUESTION)


@every_client
@pytest.mark.parametrize("status", [400, 401, 404, 500, 503])
async def test_error_status_means_unavailable(connect: Connect, status: int) -> None:
    server = Server({"error": {"message": "no"}}, status=status)

    with pytest.raises(ModelUnavailableError) as caught:
        await connect(server).generate(QUESTION)

    assert caught.value.__cause__ is not None
    assert caught.value.tokens == 0


@every_client
async def test_error_page_of_a_proxy_means_unavailable(connect: Connect) -> None:
    with pytest.raises(ModelUnavailableError):
        await connect(Server(raw="<h1>Bad gateway</h1>", status=502)).generate(QUESTION)


@every_client
@pytest.mark.parametrize("failure", ["ConnectError", "ReadTimeout"])
async def test_failed_connection_means_unavailable(connect: Connect, failure: str) -> None:
    with pytest.raises(ModelUnavailableError):
        await connect(Server(failure=failure)).generate(QUESTION)


@pytest.mark.parametrize(
    ("connect", "body", "usage"),
    [
        pytest.param(groq, groq_answer(""), TokenUsage(5, 7), id="groq"),
        pytest.param(groq, groq_answer(None), TokenUsage(5, 7), id="groq-null"),
        pytest.param(gemini, gemini_answer(), TokenUsage(5, 7), id="gemini-no-parts"),
        pytest.param(gemini, {}, None, id="gemini-no-candidates"),
        pytest.param(claude, claude_answer(), TokenUsage(5, 7), id="claude-no-blocks"),
        pytest.param(ollama, ollama_answer(""), TokenUsage(5, 7), id="ollama"),
        pytest.param(ollama, ollama_answer(None), TokenUsage(5, 7), id="ollama-null"),
    ],
)
async def test_answer_without_text_is_returned_with_its_usage(
    connect: Connect, body: Json, usage: TokenUsage | None
) -> None:
    assert await connect(Server(body)).generate(QUESTION) == Completion("", "stop", usage)


@pytest.mark.parametrize(
    ("connect", "body"),
    [
        pytest.param(groq, groq_answer(["Hello"]), id="groq"),
        pytest.param(claude, claude_answer({"type": "text", "text": 5}), id="claude"),
        pytest.param(ollama, ollama_answer({"text": "Hello"}), id="ollama"),
    ],
)
async def test_answer_that_is_not_a_text_is_a_model_error(connect: Connect, body: Json) -> None:
    with pytest.raises(ModelUnavailableError):
        await connect(Server(body)).generate(QUESTION)


@pytest.mark.parametrize(
    ("connect", "raw"),
    [
        pytest.param(groq, "{", id="groq-cut-json"),
        pytest.param(groq, '{"choices": []}', id="groq-no-choices"),
        pytest.param(groq, '{"error": {"message": "boom"}}', id="groq-error-with-200"),
        pytest.param(gemini, "<h1>Sign in to the Wi-Fi</h1>", id="gemini-html"),
        pytest.param(claude, "{", id="claude-cut-json"),
        pytest.param(claude, '{"type": "error", "error": {"message": "boom"}}', id="claude-error-with-200"),
        pytest.param(ollama, "<h1>Sign in to the Wi-Fi</h1>", id="ollama-html"),
        pytest.param(ollama, '{"error": "llama runner process has terminated"}', id="ollama-error-with-200"),
        pytest.param(ollama, '{"message": null}', id="ollama-null-message"),
    ],
)
async def test_malformed_answer_is_a_model_error(connect: Connect, raw: str) -> None:
    with pytest.raises(ModelError):
        await connect(Server(raw=raw)).generate(QUESTION)


# ---------- Groq ----------


async def test_groq_request() -> None:
    server = Server(groq_answer("Hello"))

    await groq(server).generate(CONVERSATION)

    assert server.sent == {
        "model": "some-model",
        "max_completion_tokens": 77,
        "messages": [
            {"role": "system", "content": "Be brief"},
            {"role": "user", "content": "Hi"},
            {"role": "assistant", "content": "Hello"},
            {"role": "user", "content": "Bye"},
        ],
    }
    assert server.requests[0].headers["authorization"] == "Bearer key"


async def test_groq_charges_the_total() -> None:
    body = groq_answer("Hello")
    body["usage"]["total_tokens"] = 20

    assert (await groq(Server(body)).generate(QUESTION)).usage == TokenUsage(5, 15)


async def test_groq_answer_without_usage() -> None:
    body = groq_answer("Hello") | {"usage": None}

    assert await groq(Server(body)).generate(QUESTION) == Completion("Hello", "stop", None)


# ---------- Gemini ----------


async def test_gemini_request() -> None:
    server = Server(gemini_answer({"text": "Hello"}))

    await gemini(server).generate(CONVERSATION)

    sent = server.sent
    assert sent["contents"] == [
        {"role": "user", "parts": [{"text": "Hi"}]},
        {"role": "model", "parts": [{"text": "Hello"}]},
        {"role": "user", "parts": [{"text": "Bye"}]},
    ]
    assert sent["systemInstruction"]["parts"] == [{"text": "Be brief"}]
    assert sent["generationConfig"] == {"maxOutputTokens": 77}
    assert server.requests[0].url.path.endswith("/models/some-model:generateContent")
    assert server.requests[0].headers["x-goog-api-key"] == "key"


async def test_gemini_request_without_system_text() -> None:
    server = Server(gemini_answer({"text": "Hello"}))

    await gemini(server).generate(QUESTION)

    assert "systemInstruction" not in server.sent


async def test_gemini_reasoning_is_not_part_of_the_answer() -> None:
    body = gemini_answer({"text": "Let me think", "thought": True}, {"text": "Hel"}, {"text": "lo"})

    assert (await gemini(Server(body)).generate(QUESTION)).text == "Hello"


async def test_gemini_thinking_is_part_of_the_output() -> None:
    body = gemini_answer({"text": "Hello"})
    body["usageMetadata"] |= {"thoughtsTokenCount": 100, "totalTokenCount": 112}

    assert (await gemini(Server(body)).generate(QUESTION)).usage == TokenUsage(5, 107)


@pytest.mark.parametrize("usage", [None, {"promptTokenCount": 5}])
async def test_gemini_answer_without_a_total_has_no_usage(usage: Json | None) -> None:
    body = gemini_answer({"text": "Hello"}) | {"usageMetadata": usage}

    assert (await gemini(Server(body)).generate(QUESTION)).usage is None


@pytest.mark.parametrize("reason", ["SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION"])
async def test_gemini_blocked_answer_is_a_refusal(reason: str) -> None:
    body = gemini_answer({"text": "Hel"}, finish_reason=reason)

    with pytest.raises(ModelRefusedError) as caught:
        await gemini(Server(body)).generate(QUESTION)

    assert caught.value.tokens == 12


async def test_gemini_blocked_prompt_is_a_refusal() -> None:
    body: Json = {"promptFeedback": {"blockReason": "SAFETY"}, "usageMetadata": {"totalTokenCount": 5}}

    with pytest.raises(ModelRefusedError) as caught:
        await gemini(Server(body)).generate(QUESTION)

    assert caught.value.tokens == 5


async def test_gemini_feedback_without_a_block_is_not_a_refusal() -> None:
    body: Json = gemini_answer({"text": "Hello"}) | {"promptFeedback": {"safetyRatings": []}}

    assert (await gemini(Server(body)).generate(QUESTION)).text == "Hello"


# ---------- Claude ----------


async def test_claude_request() -> None:
    server = Server(claude_answer(claude_text("Hello")))

    await claude(server).generate(CONVERSATION)

    assert server.sent == {
        "model": "some-model",
        "max_tokens": 77,
        "system": "Be brief",
        "messages": [
            {"role": "user", "content": "Hi"},
            {"role": "assistant", "content": "Hello"},
            {"role": "user", "content": "Bye"},
        ],
        "output_config": {"effort": "medium"},
        "fallbacks": "default",
    }
    headers = server.requests[0].headers
    assert headers["x-api-key"] == "key"
    assert headers["anthropic-beta"] == "server-side-fallback-2026-07-01"


async def test_claude_request_without_system_text() -> None:
    server = Server(claude_answer(claude_text("Hello")))

    await claude(server).generate(QUESTION)

    assert "system" not in server.sent


async def test_claude_joins_the_text_and_skips_the_thinking() -> None:
    thinking = {"type": "thinking", "thinking": "Let me think", "signature": "s"}
    body = claude_answer(thinking, claude_text("Hel"), claude_text("lo"))

    assert await claude(Server(body)).generate(QUESTION) == Completion("Hello", "stop", TokenUsage(5, 7))


async def test_claude_refusal_keeps_the_tokens() -> None:
    body = claude_answer(claude_text("Hel"), stop_reason="refusal")

    with pytest.raises(ModelRefusedError) as caught:
        await claude(Server(body)).generate(QUESTION)

    assert caught.value.tokens == 12


async def test_claude_answer_without_usage_cannot_be_read() -> None:
    body = claude_answer(claude_text("Hello"))
    del body["usage"]

    with pytest.raises(ModelUnavailableError):
        await claude(Server(body)).generate(QUESTION)


# ---------- Ollama ----------


async def test_ollama_request() -> None:
    server = Server(ollama_answer("Hello"))

    await ollama(server).generate(CONVERSATION)

    assert server.sent == {
        "model": "some-model",
        "messages": [
            {"role": "system", "content": "Be brief"},
            {"role": "user", "content": "Hi"},
            {"role": "assistant", "content": "Hello"},
            {"role": "user", "content": "Bye"},
        ],
        "stream": False,
        "think": False,
        "options": {"num_predict": 77},
    }
    assert str(server.requests[0].url) == "http://ollama:11434/api/chat"


def test_ollama_is_free() -> None:
    assert ollama(Server()).is_free


@pytest.mark.parametrize("missing", ["prompt_eval_count", "eval_count"])
async def test_ollama_answer_without_a_number_has_no_usage(missing: str) -> None:
    body = ollama_answer("Hello")
    del body[missing]

    assert (await ollama(Server(body)).generate(QUESTION)).usage is None


async def test_local_models_are_listed() -> None:
    server = Server({"models": [{"name": "qwen3.5:4b", "size": 1}, {"name": "llama3.2:latest"}]})

    models = await list_local_models("http://ollama:11434", server.transport())

    assert models == {"qwen3.5:4b", "llama3.2:latest"}
    assert str(server.requests[0].url) == "http://ollama:11434/api/tags"


@pytest.mark.parametrize(
    "server",
    [
        pytest.param(Server({"models": []}), id="nothing-pulled"),
        pytest.param(Server({"error": "no"}, status=500), id="error"),
        pytest.param(Server(failure="ConnectError"), id="not-running"),
        pytest.param(Server(failure="ReadTimeout"), id="hangs"),
    ],
)
async def test_no_local_models(server: Server) -> None:
    assert await list_local_models("http://ollama:11434", server.transport()) == frozenset()


@pytest.mark.parametrize("raw", ["<h1>Another service</h1>", '{"models": null}', "[]"])
async def test_unexpected_list_means_no_local_models(raw: str) -> None:
    assert await list_local_models("http://ollama:11434", Server(raw=raw).transport()) == frozenset()


async def test_request_too_big_for_groq_is_a_matter_of_its_quota() -> None:
    server = Server({"error": {"message": "Request too large", "code": "rate_limit_exceeded"}}, status=413)

    with pytest.raises(ModelQuotaError, match="too long"):
        await groq(server).generate(QUESTION)
