"""The limits as a client sees them: statuses, codes, Retry-After and /api/usage."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import LimitSettings
from app.core.exceptions import ModelUnavailableError
from app.modules.auth.models import UserModel
from app.modules.auth.passwords import hash_password
from app.modules.chats.models import ChatModel
from app.modules.limits.models import AnswerSlotModel
from tests.fakes import FakeAI
from tests.integration.conftest import AuthHeaders, MakeUser

PASSWORD = "correct horse battery"
DAY = 24 * 3600

type Connect = Callable[[str], Awaitable[AsyncClient]]


@pytest.fixture
async def connect(app: FastAPI) -> AsyncIterator[Connect]:
    """Open clients that send their requests from the given address."""
    async with AsyncExitStack() as stack:

        async def open_client(address: str) -> AsyncClient:
            transport = ASGITransport(app, client=(address, 50000))
            return await stack.enter_async_context(AsyncClient(transport=transport, base_url="http://test"))

        yield open_client


@pytest.fixture
async def account(session: AsyncSession) -> UserModel:
    """The user ``ann``, who can sign in with ``PASSWORD``."""
    account = UserModel(login="ann", password_hash=await hash_password(PASSWORD))
    session.add(account)
    await session.commit()
    return account


@pytest.fixture
async def other(app: FastAPI, make_user: MakeUser, auth_headers: AuthHeaders) -> AsyncIterator[AsyncClient]:
    """An HTTP client signed in as another user."""
    headers = auth_headers(await make_user("other"))
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test", headers=headers) as client:
        yield client


async def new_chat(client: AsyncClient) -> int:
    chat_id: int = (await client.post("/api/chats")).json()["id"]
    return chat_id


async def ask(client: AsyncClient, chat_id: int) -> Response:
    return await client.post(f"/api/chats/{chat_id}/messages", json={"prompt": "Hi!"})


async def sign_in(client: AsyncClient, password: str = PASSWORD, login: str = "ann") -> Response:
    return await client.post("/api/auth/login", data={"username": login, "password": password})


async def end_windows(session: AsyncSession) -> None:
    await session.execute(text("UPDATE limit_counters SET resets_at = now() - interval '1 second'"))
    await session.commit()


def assert_refused(response: Response, code: str, longest_wait: int, status: int = 429) -> None:
    assert response.status_code == status, response.text
    assert set(response.json()) == {"detail", "code"}
    assert response.json()["code"] == code
    assert 0 < int(response.headers["Retry-After"]) <= longest_wait


# ---------- sign-in ----------


async def test_lock_holds_even_for_the_right_password(
    anonymous: AsyncClient, account: UserModel, limit_settings: LimitSettings, session: AsyncSession
) -> None:
    limit_settings.login_attempts = 2
    for _ in range(2):
        assert (await sign_in(anonymous, "wrong password")).status_code == 401

    assert_refused(await sign_in(anonymous), "too_many_attempts", limit_settings.login_window_seconds)

    await end_windows(session)
    assert (await sign_in(anonymous)).status_code == 200


async def test_lock_ignores_how_the_login_is_written(
    anonymous: AsyncClient, limit_settings: LimitSettings
) -> None:
    limit_settings.login_attempts = 1
    await sign_in(anonymous, login="ann")

    assert (await sign_in(anonymous, login=" ANN ")).status_code == 429


async def test_success_clears_the_failed_attempts(
    anonymous: AsyncClient, account: UserModel, limit_settings: LimitSettings
) -> None:
    limit_settings.login_attempts = 2

    statuses = [
        (await sign_in(anonymous, password)).status_code
        for password in ("wrong password", PASSWORD, "wrong password", PASSWORD)
    ]

    assert statuses == [401, 200, 401, 200]


async def test_another_address_is_not_locked_out(
    connect: Connect, account: UserModel, limit_settings: LimitSettings
) -> None:
    limit_settings.login_attempts = 1
    attacker, owner = await connect("203.0.113.7"), await connect("203.0.113.8")
    await sign_in(attacker, "wrong password")

    assert (await sign_in(attacker)).status_code == 429
    assert (await sign_in(owner)).status_code == 200


async def test_addresses_of_one_ipv6_network_share_the_lock(
    connect: Connect, limit_settings: LimitSettings
) -> None:
    limit_settings.login_attempts = 1
    first, second = await connect("2001:db8:1:2::1"), await connect("2001:db8:1:2::2")
    await sign_in(first)

    assert (await sign_in(second)).status_code == 429


async def test_exactly_the_limit_of_parallel_guesses_is_checked(
    anonymous: AsyncClient, account: UserModel, limit_settings: LimitSettings
) -> None:
    limit_settings.login_attempts = 2

    responses = await asyncio.gather(*(sign_in(anonymous, "wrong password") for _ in range(6)))

    assert sorted(response.status_code for response in responses) == [401] * 2 + [429] * 4


async def test_registrations_are_limited_per_address(
    connect: Connect, limit_settings: LimitSettings, user: UserModel
) -> None:
    limit_settings.registrations_per_hour = 1
    crowd, neighbour = await connect("203.0.113.7"), await connect("203.0.113.8")
    body = {"login": user.login, "password": PASSWORD}
    assert (await crowd.post("/api/auth/register", json=body)).status_code == 409

    # The refused sign-up counts too
    response = await crowd.post("/api/auth/register", json=body | {"login": "second"})

    assert_refused(response, "too_many_requests", 3600)
    assert (await neighbour.post("/api/auth/register", json=body | {"login": "third"})).status_code == 201


# ---------- questions ----------


@pytest.mark.parametrize(("field", "longest_wait"), [("messages_per_minute", 60), ("messages_per_day", DAY)])
async def test_messages_are_limited_per_user(
    client: AsyncClient,
    other: AsyncClient,
    chat_ai: FakeAI,
    limit_settings: LimitSettings,
    session: AsyncSession,
    field: str,
    longest_wait: int,
) -> None:
    setattr(limit_settings, field, 1)
    chat_id = await new_chat(client)
    assert (await ask(client, chat_id)).status_code == 200

    assert_refused(await ask(client, chat_id), "too_many_requests", longest_wait)
    assert len(chat_ai.contexts) == 1

    assert (await ask(other, await new_chat(other))).status_code == 200
    await end_windows(session)
    assert (await ask(client, chat_id)).status_code == 200


async def test_suggestions_are_limited(
    client: AsyncClient, chat_ai: FakeAI, helper_ai: FakeAI, limit_settings: LimitSettings
) -> None:
    limit_settings.suggestions_per_minute = 1
    chat_ai.text = "Shall I go on?"
    chat_id = await new_chat(client)
    await ask(client, chat_id)
    assert (await client.get(f"/api/chats/{chat_id}/suggestions")).status_code == 200
    asked = len(helper_ai.contexts)

    response = await client.get(f"/api/chats/{chat_id}/suggestions")

    assert_refused(response, "too_many_requests", 60)
    assert len(helper_ai.contexts) == asked


async def test_spent_budget_stops_only_its_user(
    client: AsyncClient, other: AsyncClient, chat_ai: FakeAI, limit_settings: LimitSettings
) -> None:
    limit_settings.tokens_per_day = 100
    chat_ai.tokens = 100
    chat_id = await new_chat(client)
    assert (await ask(client, chat_id)).status_code == 200

    assert_refused(await ask(client, chat_id), "token_budget_exceeded", DAY)
    assert len(chat_ai.contexts) == 1
    assert (await ask(other, await new_chat(other))).status_code == 200


async def test_spent_service_budget_stops_everyone(
    client: AsyncClient, other: AsyncClient, chat_ai: FakeAI, limit_settings: LimitSettings
) -> None:
    limit_settings.total_tokens_per_day = 100
    chat_ai.tokens = 100
    assert (await ask(client, await new_chat(client))).status_code == 200

    response = await ask(other, await new_chat(other))

    assert_refused(response, "service_budget_exceeded", DAY, status=503)
    assert len(chat_ai.contexts) == 1


# ---------- one question at a time ----------


async def test_second_question_waits_for_the_first(client: AsyncClient, chat_ai: FakeAI) -> None:
    chat_id, another_chat = await new_chat(client), await new_chat(client)
    meanwhile: list[Response] = []

    async def ask_again() -> None:
        meanwhile.extend([await ask(client, chat_id), await ask(client, another_chat)])

    chat_ai.during = ask_again

    assert (await ask(client, chat_id)).status_code == 200
    for response in meanwhile:
        assert_refused(response, "answer_in_progress", 5)
    assert len(meanwhile) == 2
    assert len(chat_ai.contexts) == 1
    assert (await client.get("/api/usage")).json()["messages"]["used"] == 1


async def test_question_during_an_answer_is_refused_before_the_budget_is_checked(
    client: AsyncClient, chat_ai: FakeAI, limit_settings: LimitSettings
) -> None:
    limit_settings.tokens_per_day = 1
    chat_id = await new_chat(client)
    meanwhile: list[Response] = []

    async def ask_again() -> None:
        meanwhile.append(await ask(client, chat_id))

    chat_ai.during = ask_again

    assert (await ask(client, chat_id)).status_code == 200
    assert [response.json().get("code") for response in meanwhile] == ["answer_in_progress"]


async def test_next_question_waits_until_the_answer_is_saved(
    client: AsyncClient, chat_ai: FakeAI, session: AsyncSession
) -> None:
    chat_id, another_chat = await new_chat(client), await new_chat(client)
    locked = asyncio.Event()

    async def lock_chat() -> None:
        chat_ai.during = None
        await session.execute(select(ChatModel.id).where(ChatModel.id == chat_id).with_for_update())
        locked.set()

    chat_ai.during = lock_chat

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        first = tasks.create_task(ask(client, chat_id))
        await locked.wait()
        while not await session.scalar(text("SELECT count(*) FROM pg_locks WHERE NOT granted")):
            pass
        second = await ask(client, another_chat)
        await session.commit()

    assert_refused(second, "answer_in_progress", 5)
    assert first.result().status_code == 200


async def test_users_ask_at_the_same_time(client: AsyncClient, other: AsyncClient, chat_ai: FakeAI) -> None:
    chat_id, other_chat = await new_chat(client), await new_chat(other)
    meanwhile: list[Response] = []

    async def ask_as_other() -> None:
        chat_ai.during = None
        meanwhile.append(await ask(other, other_chat))

    chat_ai.during = ask_as_other

    assert (await ask(client, chat_id)).status_code == 200
    assert [response.status_code for response in meanwhile] == [200]


async def test_next_question_is_answered_after_a_success(client: AsyncClient) -> None:
    chat_id = await new_chat(client)

    assert [(await ask(client, chat_id)).status_code for _ in range(2)] == [200, 200]


async def test_next_question_is_answered_after_a_model_error(client: AsyncClient, chat_ai: FakeAI) -> None:
    chat_id = await new_chat(client)
    chat_ai.error = ModelUnavailableError("The model is down")
    assert (await ask(client, chat_id)).status_code == 503

    chat_ai.error = None

    assert (await ask(client, chat_id)).status_code == 200


async def test_next_question_is_answered_after_a_crash(client: AsyncClient, chat_ai: FakeAI) -> None:
    chat_id = await new_chat(client)
    chat_ai.error = RuntimeError("a bug")
    with pytest.raises(RuntimeError, match="a bug"):
        await ask(client, chat_id)

    chat_ai.error = None

    assert (await ask(client, chat_id)).status_code == 200


@pytest.mark.parametrize(("expires_in", "status"), [("-1 second", 200), ("1 minute", 429)])
async def test_slot_of_a_crashed_server_expires(
    client: AsyncClient, user: UserModel, session: AsyncSession, expires_in: str, status: int
) -> None:
    chat_id = await new_chat(client)
    expires_at = func.now() + text(f"interval '{expires_in}'")
    session.add(AnswerSlotModel(user_id=user.id, token="crashed", expires_at=expires_at))
    await session.commit()

    assert (await ask(client, chat_id)).status_code == status


# ---------- usage ----------


async def test_usage_of_a_new_user_is_zero(client: AsyncClient, limit_settings: LimitSettings) -> None:
    response = await client.get("/api/usage")

    assert response.status_code == 200
    assert response.json() == {
        "messages": {"limit": limit_settings.messages_per_day, "used": 0, "resets_in": 0},
        "tokens": {"limit": limit_settings.tokens_per_day, "used": 0, "resets_in": 0},
    }


async def test_usage_counts_messages_and_tokens(
    client: AsyncClient, other: AsyncClient, chat_ai: FakeAI, helper_ai: FakeAI
) -> None:
    chat_ai.tokens, helper_ai.tokens = 30, 7
    await ask(client, await new_chat(client))

    usage = (await client.get("/api/usage")).json()

    assert (usage["messages"]["used"], usage["tokens"]["used"]) == (1, 37)
    assert DAY - 60 < usage["messages"]["resets_in"] <= DAY
    assert DAY - 60 < usage["tokens"]["resets_in"] <= DAY
    assert (await other.get("/api/usage")).json()["tokens"]["used"] == 0


async def test_usage_of_an_overspent_budget_is_the_limit(
    client: AsyncClient, chat_ai: FakeAI, limit_settings: LimitSettings
) -> None:
    chat_ai.tokens = limit_settings.tokens_per_day + 1
    await ask(client, await new_chat(client))

    tokens = (await client.get("/api/usage")).json()["tokens"]

    assert tokens["used"] == tokens["limit"]


async def test_question_refused_by_the_budget_is_not_counted(
    client: AsyncClient, chat_ai: FakeAI, limit_settings: LimitSettings
) -> None:
    chat_ai.tokens = limit_settings.tokens_per_day
    chat = await new_chat(client)
    await ask(client, chat)

    assert (await ask(client, chat)).json()["code"] == "token_budget_exceeded"
    assert (await client.get("/api/usage")).json()["messages"]["used"] == 1


async def test_question_the_model_failed_to_answer_is_counted(client: AsyncClient, chat_ai: FakeAI) -> None:
    chat_ai.error = ModelUnavailableError("The model is down")

    assert (await ask(client, await new_chat(client))).status_code == 503
    assert (await client.get("/api/usage")).json()["messages"]["used"] == 1


async def test_taken_login_does_not_use_up_the_accounts_of_the_address(
    anonymous: AsyncClient, user: UserModel, limit_settings: LimitSettings
) -> None:
    limit_settings.accounts_per_day = 1
    for login, status in [(user.login, 409), ("someone", 201), ("another", 429)]:
        response = await anonymous.post(
            "/api/auth/register", json={"login": login, "password": "correct-horse"}
        )
        assert response.status_code == status


async def test_usage_needs_a_sign_in(anonymous: AsyncClient) -> None:
    response = await anonymous.get("/api/usage")

    assert response.status_code == 401
    assert response.json()["code"] == "not_authenticated"
