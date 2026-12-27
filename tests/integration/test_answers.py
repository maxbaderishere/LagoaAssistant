"""Asking a question: what is saved, what the model sees, what a failure leaves behind."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from starlette.types import Message

from app.core.config import AISettings, HelperModelSpec, HelperRole, LimitSettings
from app.core.db.session import create_sessionmaker
from app.core.exceptions import ModelQuotaError, ModelRefusedError, ModelUnavailableError
from app.gateway.types import AssistantMessage, InferenceRequest, UserMessage
from app.infrastructure.ai.registry import ModelInfo, ModelRegistry
from app.modules.auth.models import UserModel
from app.modules.chats.models import ChatModel, MessageModel, SummaryModel
from app.modules.limits.models import AnswerSlotModel
from app.modules.limits.service import LimitService
from tests.fakes import FakeAI
from tests.integration.conftest import AuthHeaders

type Sessions = async_sessionmaker[AsyncSession]


@pytest.fixture
async def chat_id(client: AsyncClient) -> int:
    """A new chat of the signed-in user."""
    created: int = (await client.post("/api/chats")).json()["id"]
    return created


async def ask(client: AsyncClient, chat_id: int, prompt: str = "Hi!", **body: Any) -> Response:
    return await client.post(f"/api/chats/{chat_id}/messages", json={"prompt": prompt, **body})


async def messages(client: AsyncClient, chat_id: int) -> list[tuple[str, str]]:
    response = await client.get(f"/api/chats/{chat_id}/messages")
    assert response.status_code == 200, response.text
    return [(message["prompt"], message["response"]) for message in response.json()]


async def title(client: AsyncClient, chat_id: int) -> str | None:
    chats = {chat["id"]: chat["title"] for chat in (await client.get("/api/chats")).json()}
    stored: str | None = chats[chat_id]
    return stored


async def spent(limits: LimitService, user: UserModel) -> int:
    return (await limits.usage(user.id)).tokens.used


def use_helper(app: FastAPI, chat_ai: FakeAI, role: HelperRole, spec: HelperModelSpec | None) -> None:
    """Offer only the chat model; the helper of the role is configured but not available."""
    registry = ModelRegistry("fake", {role: spec})
    registry.add_chat_model(ModelInfo("fake", "Fake", "groq"), chat_ai)
    app.state.models = registry


# ---------- an answer ----------


async def test_answer_is_returned_and_saved(client: AsyncClient, chat_ai: FakeAI) -> None:
    chat_id = (await client.post("/api/chats")).json()["id"]

    response = await client.post(f"/api/chats/{chat_id}/messages", json={"prompt": "Hi!"})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["answer"] == "An answer."
    assert body["model"] == "fake"
    assert body["chat"]["title"] == "Helper text"
    messages = (await client.get(f"/api/chats/{chat_id}/messages")).json()
    assert messages == [{"id": 1, "prompt": "Hi!", "response": "An answer."}]


async def test_returned_chat_is_the_one_in_the_list(client: AsyncClient, chat_id: int) -> None:
    for prompt in ("First", "Second"):
        response = await ask(client, chat_id, prompt)

        assert [response.json()["chat"]] == (await client.get("/api/chats")).json()


async def test_model_sees_the_earlier_messages(client: AsyncClient, chat_id: int, chat_ai: FakeAI) -> None:
    chat_ai.text = "Hello!"
    await ask(client, chat_id, "Hi!")

    await ask(client, chat_id, "How are you?")

    assert chat_ai.requests == [
        InferenceRequest((UserMessage("Hi!"),), model="fake"),
        InferenceRequest(
            (UserMessage("Hi!"), AssistantMessage("Hello!"), UserMessage("How are you?")), model="fake"
        ),
    ]


async def test_prompt_is_saved_exactly_as_written(client: AsyncClient, chat_id: int, chat_ai: FakeAI) -> None:
    prompt = "  def f():\n\treturn '\\0' 🙂  \n"

    await ask(client, chat_id, prompt)

    assert await messages(client, chat_id) == [(prompt, "An answer.")]
    assert chat_ai.requests[0].messages[-1].text == prompt


async def test_picked_model_answers(app: FastAPI, client: AsyncClient, chat_id: int, chat_ai: FakeAI) -> None:
    app.state.models.add_chat_model(ModelInfo("other", "Other", "groq"), FakeAI("Another answer."))

    response = await ask(client, chat_id, model="other")

    assert response.json()["model"] == "other"
    assert response.json()["answer"] == "Another answer."
    assert chat_ai.requests == []


async def test_longest_prompt_is_accepted(client: AsyncClient, chat_id: int) -> None:
    assert (await ask(client, chat_id, "x" * 16_000)).status_code == 200


@pytest.mark.parametrize(
    "prompt",
    [
        "",
        "  ",
        " \n\t\u00a0",
        "a\0b",
        "x" * 16_001,
        None,
        5,
        "\ud800",
    ],
)
async def test_bad_prompt_is_rejected(
    client: AsyncClient, chat_id: int, chat_ai: FakeAI, limits: LimitService, user: UserModel, prompt: object
) -> None:
    response = await client.post(
        f"/api/chats/{chat_id}/messages",
        content=json.dumps({"prompt": prompt}),
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "invalid_request"
    assert [error["loc"] for error in response.json()["errors"]] == [["body", "prompt"]]
    assert chat_ai.requests == []
    assert (await limits.usage(user.id)).messages.used == 0


# ---------- failures ----------


async def test_half_an_emoji_in_the_answer_does_not_lose_it(
    client: AsyncClient, chat_id: int, chat_ai: FakeAI
) -> None:
    chat_ai.text = "Cut off \ud83d"

    response = await ask(client, chat_id)

    assert response.status_code == 200
    assert response.json()["answer"].startswith("Cut off")


@pytest.mark.parametrize("model", ["\ud800", "a\0b", "x" * 201])
async def test_bad_model_id_is_rejected(client: AsyncClient, chat_id: int, model: str) -> None:
    response = await client.post(
        f"/api/chats/{chat_id}/messages",
        content=json.dumps({"prompt": "Hi!", "model": model}),
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422, response.text
    assert [error["loc"] for error in response.json()["errors"]] == [["body", "model"]]


async def test_unknown_model_is_refused_before_anything_is_counted(
    client: AsyncClient, chat_id: int, limits: LimitService, user: UserModel
) -> None:
    response = await ask(client, chat_id, model="nope")

    assert (response.status_code, response.json()["code"]) == (400, "unknown_model")
    assert (await limits.usage(user.id)).messages.used == 0


async def test_question_without_any_model_is_refused(app: FastAPI, client: AsyncClient, chat_id: int) -> None:
    app.state.models = ModelRegistry("fake", {})

    response = await ask(client, chat_id)

    assert (response.status_code, response.json()["code"]) == (503, "no_models")


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (ModelUnavailableError("down", tokens=7), 503, "model_unavailable"),
        (ModelQuotaError("quota", tokens=7), 503, "model_quota_exceeded"),
        (ModelRefusedError("no", tokens=7), 422, "model_refused"),
    ],
)
async def test_failed_answer_saves_nothing_but_costs_its_tokens(
    client: AsyncClient,
    chat_id: int,
    chat_ai: FakeAI,
    limits: LimitService,
    user: UserModel,
    error: Exception,
    status: int,
    code: str,
) -> None:
    chat_ai.error = error

    response = await ask(client, chat_id)

    assert (response.status_code, response.json()["code"]) == (status, code)
    assert await messages(client, chat_id) == []
    assert await title(client, chat_id) is None
    assert await spent(limits, user) == 7


async def test_empty_answer_is_not_saved_but_costs_its_tokens(
    client: AsyncClient, chat_id: int, chat_ai: FakeAI, limits: LimitService, user: UserModel
) -> None:
    chat_ai.text, chat_ai.tokens = "<think>Hm", 7

    response = await ask(client, chat_id)

    assert (response.status_code, response.json()["code"]) == (502, "empty_answer")
    assert await messages(client, chat_id) == []
    assert await spent(limits, user) == 7


async def test_question_can_be_repeated_after_a_failure(
    client: AsyncClient, chat_id: int, chat_ai: FakeAI
) -> None:
    chat_ai.error = ModelUnavailableError("down")
    await ask(client, chat_id)
    chat_ai.error = None

    response = await ask(client, chat_id)

    assert response.status_code == 200
    assert response.json()["chat"]["title"] == "Helper text"


async def test_model_that_takes_too_long_is_cancelled(
    client: AsyncClient, chat_id: int, chat_ai: FakeAI, ai_settings: AISettings
) -> None:
    ai_settings.answer_timeout = 0.02
    hanging = Hanging()
    chat_ai.during = hanging

    response = await ask(client, chat_id)

    assert (response.status_code, response.json()["code"]) == (503, "model_unavailable")
    assert hanging.cancelled
    assert await messages(client, chat_id) == []
    chat_ai.during, ai_settings.answer_timeout = None, 10
    assert (await ask(client, chat_id)).status_code == 200


async def test_failing_summary_does_not_spoil_the_answer(
    client: AsyncClient, chat_id: int, registry: ModelRegistry, session: AsyncSession
) -> None:
    broken = FakeAI()
    broken.error = ModelUnavailableError("down")
    registry.add_helper("summary", broken)

    statuses = [(await ask(client, chat_id, f"q{n}")).status_code for n in range(6)]

    assert statuses == [200] * 6
    assert len(broken.requests) == 1
    assert len(await messages(client, chat_id)) == 6
    assert await session.scalar(select(func.count()).select_from(SummaryModel)) == 0


# ---------- the user stops the request ----------


class Hanging:
    """Work that never ends. Remembers whether it was cancelled."""

    def __init__(self, started: Callable[[], object] = lambda: None) -> None:
        self.cancelled = False
        self._started = started

    async def __call__(self) -> None:
        self._started()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise


async def ask_until_hang_up(
    app: FastAPI, headers: dict[str, str], chat_id: int, hang_up: asyncio.Event, prompt: str = "Hi!"
) -> list[Message]:
    """Ask as a server would pass it on when the client disconnects at the event."""
    path = f"/api/chats/{chat_id}/messages"
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (name.lower().encode(), value.encode())
            for name, value in (headers | {"Content-Type": "application/json"}).items()
        ],
        "client": ("127.0.0.1", 1234),
        "server": ("test", 80),
    }
    body = [{"type": "http.request", "body": json.dumps({"prompt": prompt}).encode(), "more_body": False}]
    sent: list[Message] = []

    async def receive() -> Message:
        if body:
            return body.pop()
        await hang_up.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    async with asyncio.timeout(10):
        await app(scope, receive, send)
    return sent


async def test_stopped_request_cancels_the_model_and_saves_nothing(
    app: FastAPI,
    client: AsyncClient,
    chat_id: int,
    user: UserModel,
    auth_headers: AuthHeaders,
    chat_ai: FakeAI,
    helper_ai: FakeAI,
    session: AsyncSession,
) -> None:
    hang_up = asyncio.Event()
    hanging = Hanging(started=hang_up.set)
    chat_ai.during = hanging

    sent = await ask_until_hang_up(app, auth_headers(user), chat_id, hang_up)

    assert sent[0]["status"] == 499
    assert hanging.cancelled
    assert helper_ai.requests == []
    assert await messages(client, chat_id) == []
    assert await title(client, chat_id) is None
    assert await session.scalar(select(func.count()).select_from(AnswerSlotModel)) == 0
    chat_ai.during = None
    assert (await ask(client, chat_id)).status_code == 200


async def test_answer_is_kept_if_the_user_leaves_while_the_title_is_made_up(
    app: FastAPI,
    client: AsyncClient,
    chat_id: int,
    user: UserModel,
    auth_headers: AuthHeaders,
    helper_ai: FakeAI,
) -> None:
    hang_up = asyncio.Event()

    async def leave() -> None:
        hang_up.set()
        await asyncio.sleep(0.01)

    helper_ai.during = leave

    sent = await ask_until_hang_up(app, auth_headers(user), chat_id, hang_up)

    assert sent[0]["status"] == 200
    assert await messages(client, chat_id) == [("Hi!", "An answer.")]
    assert await title(client, chat_id) == "Helper text"


async def test_second_question_is_refused_while_the_first_is_answered(
    client: AsyncClient, chat_id: int, chat_ai: FakeAI
) -> None:
    refused: list[Response] = []

    async def ask_again() -> None:
        refused.append(await ask(client, chat_id, "Second"))

    chat_ai.during = ask_again

    assert (await ask(client, chat_id, "First")).status_code == 200

    assert [(r.status_code, r.json()["code"]) for r in refused] == [(429, "answer_in_progress")]
    assert await messages(client, chat_id) == [("First", "An answer.")]


async def test_wrong_chat_or_model_is_reported_even_while_a_question_is_answered(
    client: AsyncClient, chat_id: int, chat_ai: FakeAI, limits: LimitService, user: UserModel
) -> None:
    refused: list[Response] = []

    async def ask_wrongly() -> None:
        refused.extend([await ask(client, chat_id + 1), await ask(client, chat_id, model="nope")])

    chat_ai.during = ask_wrongly

    assert (await ask(client, chat_id)).status_code == 200

    assert [(r.status_code, r.json()["code"]) for r in refused] == [
        (404, "chat_not_found"),
        (400, "unknown_model"),
    ]
    assert (await limits.usage(user.id)).messages.used == 1


# ---------- the title ----------


async def test_next_question_does_not_wait_for_the_title(
    client: AsyncClient, chat_id: int, helper_ai: FakeAI
) -> None:
    statuses: list[int] = []

    async def next_question() -> None:
        helper_ai.during = None
        statuses.append((await ask(client, chat_id, "And?")).status_code)

    helper_ai.during = next_question

    await ask(client, chat_id)

    assert statuses == [200]


async def test_only_the_first_question_names_the_chat(
    client: AsyncClient, chat_id: int, helper_ai: FakeAI
) -> None:
    await ask(client, chat_id, "First")
    helper_ai.text = "Another title"

    response = await ask(client, chat_id, "Second")

    assert response.json()["chat"]["title"] == "Helper text"
    assert len(helper_ai.requests) == 1


@pytest.mark.parametrize("failure", ["error", "unusable", "timeout"])
async def test_question_names_the_chat_when_the_title_model_fails(
    client: AsyncClient, chat_id: int, helper_ai: FakeAI, ai_settings: AISettings, failure: str
) -> None:
    if failure == "error":
        helper_ai.error = ModelUnavailableError("down")
    elif failure == "unusable":
        helper_ai.text = '"".'
    else:
        ai_settings.helper_timeout = 0.02
        helper_ai.during = asyncio.Event().wait

    response = await ask(client, chat_id, " What \n is " + "love" * 50)

    assert response.status_code == 200
    assert len(helper_ai.requests) == 1
    expected = ("What is " + "love" * 50)[:100]
    assert response.json()["chat"]["title"] == await title(client, chat_id) == expected


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        (None, "An answer"),
        (HelperModelSpec(provider="ollama", model="gone", fallback="chat"), "An answer"),
        (HelperModelSpec(provider="ollama", model="gone"), "Hi!"),
    ],
)
async def test_model_of_the_chat_makes_up_the_title_only_if_allowed(
    app: FastAPI,
    client: AsyncClient,
    chat_id: int,
    chat_ai: FakeAI,
    spec: HelperModelSpec | None,
    expected: str,
) -> None:
    use_helper(app, chat_ai, "title", spec)

    response = await ask(client, chat_id)

    assert response.json()["chat"]["title"] == expected


async def test_chat_renamed_during_the_answer_keeps_the_title_of_the_user(
    client: AsyncClient, chat_id: int, chat_ai: FakeAI, helper_ai: FakeAI
) -> None:
    chat_ai.during = lambda: client.patch(f"/api/chats/{chat_id}", json={"title": "Mine"})

    response = await ask(client, chat_id)

    assert response.json()["chat"]["title"] == await title(client, chat_id) == "Mine"
    assert helper_ai.requests == []


async def test_chat_renamed_while_its_title_is_made_up_keeps_the_title_of_the_user(
    client: AsyncClient, chat_id: int, helper_ai: FakeAI
) -> None:
    helper_ai.during = lambda: client.patch(f"/api/chats/{chat_id}", json={"title": "Mine"})

    response = await ask(client, chat_id)

    assert response.json()["chat"]["title"] == await title(client, chat_id) == "Mine"


@pytest.mark.parametrize("failure", ["error", "unusable"])
async def test_chat_renamed_while_making_up_a_title_fails_is_returned_with_the_title_of_the_user(
    client: AsyncClient, chat_id: int, helper_ai: FakeAI, failure: str
) -> None:
    helper_ai.during = lambda: client.patch(f"/api/chats/{chat_id}", json={"title": "Mine"})
    if failure == "error":
        helper_ai.error = ModelUnavailableError("down")
    else:
        helper_ai.text = '""'

    response = await ask(client, chat_id)

    assert await title(client, chat_id) == "Mine"
    assert response.json()["chat"]["title"] == "Mine"


# ---------- the chat is deleted meanwhile ----------


@pytest.mark.parametrize("busy", ["answer", "title"])
async def test_chat_deleted_during_a_question_is_reported_missing_and_leaves_nothing(
    client: AsyncClient,
    chat_id: int,
    chat_ai: FakeAI,
    helper_ai: FakeAI,
    session: AsyncSession,
    limits: LimitService,
    user: UserModel,
    busy: str,
) -> None:
    chat_ai.tokens = 7
    (chat_ai if busy == "answer" else helper_ai).during = lambda: client.delete(f"/api/chats/{chat_id}")

    response = await ask(client, chat_id)

    assert (response.status_code, response.json()["code"]) == (404, "chat_not_found")
    for model in (ChatModel, MessageModel, SummaryModel, AnswerSlotModel):
        assert await session.scalar(select(func.count()).select_from(model)) == 0
    assert await spent(limits, user) == 7


async def test_chat_deleted_while_its_summary_is_written_leaves_nothing(
    client: AsyncClient, chat_id: int, registry: ModelRegistry, session: AsyncSession
) -> None:
    summariser = FakeAI("Summary")
    summariser.during = lambda: client.delete(f"/api/chats/{chat_id}")
    registry.add_helper("summary", summariser)

    statuses = [(await ask(client, chat_id, f"q{n}")).status_code for n in range(5)]

    assert statuses == [200] * 5
    assert len(summariser.requests) == 1
    for model in (ChatModel, MessageModel, SummaryModel):
        assert await session.scalar(select(func.count()).select_from(model)) == 0


# ---------- tokens ----------


async def test_answer_title_and_summary_are_charged(
    client: AsyncClient,
    chat_id: int,
    registry: ModelRegistry,
    chat_ai: FakeAI,
    helper_ai: FakeAI,
    limits: LimitService,
    user: UserModel,
) -> None:
    registry.add_helper("summary", FakeAI("Summary", tokens=1000))
    chat_ai.tokens, helper_ai.tokens = 1, 100

    used = []
    for n in range(5):
        await ask(client, chat_id, f"q{n}")
        used.append(await spent(limits, user))

    assert used == [101, 102, 103, 104, 1105]


async def test_failed_title_is_charged(
    client: AsyncClient,
    chat_id: int,
    chat_ai: FakeAI,
    helper_ai: FakeAI,
    limits: LimitService,
    user: UserModel,
) -> None:
    chat_ai.tokens = 1
    helper_ai.error = ModelUnavailableError("down", tokens=100)

    await ask(client, chat_id)

    assert await spent(limits, user) == 101


async def test_question_over_the_token_budget_does_not_reach_the_model(
    client: AsyncClient, chat_id: int, chat_ai: FakeAI, limit_settings: LimitSettings
) -> None:
    limit_settings.tokens_per_day = 7
    chat_ai.tokens = 7
    await ask(client, chat_id)

    response = await ask(client, chat_id)

    assert (response.status_code, response.json()["code"]) == (429, "token_budget_exceeded")
    assert len(chat_ai.requests) == 1


@pytest.mark.usefixtures("question")
async def test_longest_answer_is_reserved_while_the_model_writes(
    client: AsyncClient,
    chat_id: int,
    chat_ai: FakeAI,
    ai_settings: AISettings,
    limits: LimitService,
    user: UserModel,
) -> None:
    chat_ai.tokens = 30
    reserved: list[int] = []

    async def look() -> None:
        reserved.append(await spent(limits, user))

    chat_ai.during = look

    await ask(client, chat_id)

    assert reserved == [chat_ai.requests[0].estimated_tokens + ai_settings.max_answer_tokens]
    assert await spent(limits, user) == 30


async def test_question_over_the_message_limit_costs_no_tokens(
    client: AsyncClient,
    chat_id: int,
    chat_ai: FakeAI,
    limit_settings: LimitSettings,
    limits: LimitService,
    user: UserModel,
) -> None:
    limit_settings.messages_per_minute = 1
    chat_ai.tokens = 7
    await ask(client, chat_id)

    response = await ask(client, chat_id)

    assert (response.status_code, response.json()["code"]) == (429, "too_many_requests")
    assert len(chat_ai.requests) == 1
    assert await spent(limits, user) == 7


def assert_unfinished_answer_is_charged(tokens: int, ai: FakeAI) -> None:
    """Check the price of the only answer: its question and up to 10 seconds of writing."""
    if ai.is_free:
        assert tokens == 0
    else:
        question = ai.requests[0].estimated_tokens
        assert question < tokens < question + 1000


@pytest.mark.parametrize("free", [False, True])
async def test_answer_stopped_by_the_user_costs_the_question_and_what_was_written(
    app: FastAPI,
    chat_id: int,
    user: UserModel,
    auth_headers: AuthHeaders,
    chat_ai: FakeAI,
    limits: LimitService,
    free: bool,
) -> None:
    chat_ai.is_free = free
    hang_up = asyncio.Event()
    chat_ai.during = Hanging(started=lambda: asyncio.get_running_loop().call_later(0.05, hang_up.set))

    sent = await ask_until_hang_up(app, auth_headers(user), chat_id, hang_up, prompt="x" * 3000)

    assert sent[0]["status"] == 499
    assert_unfinished_answer_is_charged(await spent(limits, user), chat_ai)


@pytest.mark.parametrize("free", [False, True])
async def test_answer_that_takes_too_long_costs_the_question_and_what_was_written(
    client: AsyncClient,
    chat_id: int,
    user: UserModel,
    chat_ai: FakeAI,
    ai_settings: AISettings,
    limits: LimitService,
    free: bool,
) -> None:
    chat_ai.is_free = free
    ai_settings.answer_timeout = 0.05
    chat_ai.during = Hanging()

    response = await ask(client, chat_id, "x" * 3000)

    assert response.status_code == 503
    assert_unfinished_answer_is_charged(await spent(limits, user), chat_ai)


async def test_unfinished_answer_costs_no_more_than_the_longest_one(
    client: AsyncClient,
    chat_id: int,
    user: UserModel,
    chat_ai: FakeAI,
    ai_settings: AISettings,
    limits: LimitService,
) -> None:
    ai_settings.answer_timeout, ai_settings.max_answer_tokens = 0.1, 2
    chat_ai.during = Hanging()

    await ask(client, chat_id)

    assert await spent(limits, user) == chat_ai.requests[0].estimated_tokens + 2


# ---------- the database connection ----------


@pytest.fixture
async def small_pool(database_url: str, engine: AsyncEngine) -> AsyncIterator[Sessions]:
    """Sessions over the same schema that share one connection and do not wait for it."""
    async with engine.connect() as connection:
        schema = await connection.scalar(text("SELECT current_schema()"))
    small = create_async_engine(
        database_url,
        connect_args={"server_settings": {"search_path": schema}},
        pool_size=1,
        max_overflow=0,
        pool_timeout=0.05,
    )
    yield create_sessionmaker(small)
    await small.dispose()


async def test_no_connection_is_held_while_the_response_is_sent(
    app: FastAPI, user: UserModel, auth_headers: AuthHeaders, small_pool: Sessions
) -> None:
    app.state.sessionmaker = small_pool
    headers = [(name.lower().encode(), value.encode()) for name, value in auth_headers(user).items()]
    scope = {"type": "http", "method": "GET", "path": "/api/chats", "query_string": b"", "headers": headers}
    statuses: list[int] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            statuses.append(message["status"])
        async with small_pool() as session:
            await session.execute(text("SELECT 1"))

    await app(scope, receive, send)

    assert statuses == [200]


async def test_no_connection_is_held_while_a_model_writes(
    app: FastAPI,
    client: AsyncClient,
    chat_id: int,
    chat_ai: FakeAI,
    helper_ai: FakeAI,
    small_pool: Sessions,
) -> None:
    app.state.sessionmaker = small_pool
    chat_ai.text = "Shall I go on?"
    queries = 0

    async def query() -> None:
        nonlocal queries
        async with small_pool() as session:
            await session.execute(text("SELECT 1"))
        queries += 1

    chat_ai.during = helper_ai.during = query

    for n in range(5):
        assert (await ask(client, chat_id, f"q{n}")).status_code == 200
    assert (await client.get(f"/api/chats/{chat_id}/suggestions")).json() == {"suggestions": ["Helper text"]}

    # 5 answers, a title, a summary and the quick replies
    assert queries == len(chat_ai.requests) + len(helper_ai.requests) == 8


# ---------- quick replies ----------

type Suggest = Callable[[], Awaitable[list[str]]]


@pytest.fixture
def suggest(client: AsyncClient, chat_id: int) -> Suggest:
    """Return the suggestions for the chat."""

    async def get() -> list[str]:
        response = await client.get(f"/api/chats/{chat_id}/suggestions")
        assert response.status_code == 200, response.text
        suggestions: list[str] = response.json()["suggestions"]
        return suggestions

    return get


@pytest.fixture
async def question(session: AsyncSession, chat_id: int) -> None:
    """The chat's last answer asks something."""
    session.add(MessageModel(chat_id=chat_id, prompt="Hi!", response="Shall I go on?"))
    await session.commit()


@pytest.mark.usefixtures("question")
async def test_replies_to_a_question_are_suggested(suggest: Suggest, helper_ai: FakeAI) -> None:
    helper_ai.text = "Yes\nNo"

    assert await suggest() == ["Yes", "No"]

    assert "Shall I go on?" in helper_ai.requests[0].messages[0].text


async def test_empty_chat_has_no_suggestions(suggest: Suggest, helper_ai: FakeAI) -> None:
    assert await suggest() == []
    assert helper_ai.requests == []


@pytest.mark.usefixtures("question")
async def test_only_the_last_answer_counts(
    suggest: Suggest, session: AsyncSession, chat_id: int, helper_ai: FakeAI
) -> None:
    session.add(MessageModel(chat_id=chat_id, prompt="Is it done?", response="Done."))
    await session.commit()

    assert await suggest() == []
    assert helper_ai.requests == []


@pytest.mark.usefixtures("question")
async def test_there_are_no_suggestions_without_models(app: FastAPI, suggest: Suggest) -> None:
    app.state.models = ModelRegistry("fake", {})

    assert await suggest() == []


@pytest.mark.usefixtures("question")
@pytest.mark.parametrize(
    ("spec", "suggestions"),
    [
        (None, ["An answer"]),
        (HelperModelSpec(provider="ollama", model="gone", fallback="chat"), ["An answer"]),
        (HelperModelSpec(provider="ollama", model="gone"), []),
    ],
)
async def test_model_of_the_chat_suggests_replies_only_if_allowed(
    app: FastAPI, suggest: Suggest, chat_ai: FakeAI, spec: HelperModelSpec | None, suggestions: list[str]
) -> None:
    use_helper(app, chat_ai, "quick_replies", spec)

    assert await suggest() == suggestions


@pytest.mark.usefixtures("question")
async def test_there_are_no_suggestions_when_the_model_fails(
    suggest: Suggest, helper_ai: FakeAI, limits: LimitService, user: UserModel
) -> None:
    helper_ai.error = ModelUnavailableError("down", tokens=7)

    assert await suggest() == []
    assert await spent(limits, user) == 7


@pytest.mark.usefixtures("question")
async def test_there_are_no_suggestions_when_the_model_takes_too_long(
    suggest: Suggest, helper_ai: FakeAI, ai_settings: AISettings
) -> None:
    ai_settings.helper_timeout = 0.02
    hanging = Hanging()
    helper_ai.during = hanging

    assert await suggest() == []
    assert hanging.cancelled


@pytest.mark.usefixtures("question")
async def test_suggestions_are_charged(
    suggest: Suggest, helper_ai: FakeAI, limits: LimitService, user: UserModel
) -> None:
    helper_ai.tokens = 7

    await suggest()

    assert await spent(limits, user) == 7


@pytest.mark.usefixtures("question")
async def test_suggestions_are_limited(
    client: AsyncClient, chat_id: int, suggest: Suggest, helper_ai: FakeAI, limit_settings: LimitSettings
) -> None:
    limit_settings.suggestions_per_minute = 1
    await suggest()

    response = await client.get(f"/api/chats/{chat_id}/suggestions")

    assert (response.status_code, response.json()["code"]) == (429, "too_many_requests")
    assert len(helper_ai.requests) == 1
