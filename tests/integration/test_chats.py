"""Chats through HTTP: creating, listing, renaming, deleting and reading the messages."""

import json
from datetime import datetime
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.schemas import MAX_ID
from app.modules.auth.models import UserModel
from app.modules.chats.models import ChatModel, MessageModel, SummaryModel
from tests.fakes import FakeAI
from tests.integration.conftest import AuthHeaders, MakeUser

NOT_FOUND = {"detail": "Chat not found", "code": "chat_not_found"}

CHAT_ENDPOINTS = [
    pytest.param("PATCH", "", {"title": "Stolen"}, id="rename"),
    pytest.param("DELETE", "", None, id="delete"),
    pytest.param("GET", "/messages", None, id="messages"),
    pytest.param("POST", "/messages", {"prompt": "Hi!"}, id="ask"),
    pytest.param("GET", "/suggestions", None, id="suggestions"),
]


async def create_chat(client: AsyncClient) -> int:
    response = await client.post("/api/chats")
    assert response.status_code == 201, response.text
    chat_id: int = response.json()["id"]
    return chat_id


async def add_messages(session: AsyncSession, chat_id: int, count: int) -> list[int]:
    """Add messages ``q1``/``a1``, ``q2``/``a2``... and return their ids."""
    messages = [MessageModel(chat_id=chat_id, prompt=f"q{n}", response=f"a{n}") for n in range(1, count + 1)]
    session.add_all(messages)
    await session.commit()
    return [message.id for message in messages]


async def titles(client: AsyncClient, **params: int) -> list[str | None]:
    response = await client.get("/api/chats", params=params)
    assert response.status_code == 200, response.text
    return [chat["title"] for chat in response.json()]


async def prompts(client: AsyncClient, chat_id: int, **params: int) -> list[str]:
    response = await client.get(f"/api/chats/{chat_id}/messages", params=params)
    assert response.status_code == 200, response.text
    return [message["prompt"] for message in response.json()]


def assert_rejected(response: Response, *loc: str) -> None:
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "invalid_request"
    assert [error["loc"] for error in response.json()["errors"]] == [list(loc)]


# ---------- one chat ----------


async def test_new_chat_is_empty_and_has_no_title(client: AsyncClient) -> None:
    response = await client.post("/api/chats")

    assert response.status_code == 201
    chat = response.json()
    assert chat["title"] is None
    assert datetime.fromisoformat(chat["created_at"]).tzinfo is not None
    assert (await client.get("/api/chats")).json() == [chat]
    assert await prompts(client, chat["id"]) == []


async def test_renamed_chat_keeps_its_new_title(client: AsyncClient) -> None:
    chat = (await client.post("/api/chats")).json()

    response = await client.patch(f"/api/chats/{chat['id']}", json={"title": "  My \n chat "})

    assert response.status_code == 200
    assert response.json() == chat | {"title": "My chat"}
    assert (await client.get("/api/chats")).json() == [chat | {"title": "My chat"}]


async def test_longest_title_is_accepted(client: AsyncClient) -> None:
    chat_id = await create_chat(client)

    response = await client.patch(f"/api/chats/{chat_id}", json={"title": "ы" * 100})

    assert response.json()["title"] == "ы" * 100


@pytest.mark.parametrize(
    "title",
    [
        "",
        " \n\t",
        "x" * 101,
        "a\0b",
        None,
        5,
        "\ud800",
    ],
)
async def test_bad_title_is_rejected(client: AsyncClient, title: object) -> None:
    chat_id = await create_chat(client)

    # Not json=, which cannot encode a lone surrogate
    response = await client.patch(
        f"/api/chats/{chat_id}",
        content=json.dumps({"title": title}),
        headers={"Content-Type": "application/json"},
    )

    assert_rejected(response, "body", "title")
    assert await titles(client) == [None]


async def test_deleted_chat_takes_its_messages_and_summary_along(
    client: AsyncClient, session: AsyncSession
) -> None:
    chat_id, other_id = await create_chat(client), await create_chat(client)
    for owner in (chat_id, other_id):
        [message_id] = await add_messages(session, owner, 1)
        session.add(SummaryModel(chat_id=owner, text="...", last_message_id=message_id))
    await session.commit()

    response = await client.delete(f"/api/chats/{chat_id}")

    assert response.status_code == 204
    assert [*await session.scalars(select(ChatModel.id))] == [other_id]
    assert [*await session.scalars(select(MessageModel.chat_id))] == [other_id]
    assert [*await session.scalars(select(SummaryModel.chat_id))] == [other_id]


# ---------- access ----------


@pytest.mark.parametrize(("method", "path", "body"), CHAT_ENDPOINTS)
async def test_chat_of_another_user_looks_like_a_missing_one(
    client: AsyncClient,
    session: AsyncSession,
    chat_ai: FakeAI,
    make_user: MakeUser,
    method: str,
    path: str,
    body: dict[str, str] | None,
) -> None:
    stranger = await make_user("stranger")
    chat = ChatModel(user_id=stranger.id, title="Private")
    session.add(chat)
    await session.commit()
    await add_messages(session, chat.id, 1)

    foreign = await client.request(method, f"/api/chats/{chat.id}{path}", json=body)
    missing = await client.request(method, f"/api/chats/{chat.id + 1}{path}", json=body)

    assert (foreign.status_code, foreign.json()) == (404, NOT_FOUND)
    assert (missing.status_code, missing.json()) == (404, NOT_FOUND)
    assert foreign.headers == missing.headers
    assert [*await session.scalars(select(ChatModel.title))] == ["Private"]
    assert await session.scalar(select(func.count()).select_from(MessageModel)) == 1
    assert chat_ai.contexts == []


@pytest.mark.parametrize(("method", "path", "body"), CHAT_ENDPOINTS)
async def test_deleted_chat_is_missing(
    client: AsyncClient, method: str, path: str, body: dict[str, str] | None
) -> None:
    chat_id = await create_chat(client)
    await client.delete(f"/api/chats/{chat_id}")

    response = await client.request(method, f"/api/chats/{chat_id}{path}", json=body)

    assert (response.status_code, response.json()) == (404, NOT_FOUND)


@pytest.mark.parametrize("chat_id", [-1, 0, MAX_ID + 1, 2**63, "abc"])
@pytest.mark.parametrize(("method", "path", "body"), CHAT_ENDPOINTS)
async def test_impossible_chat_id_is_rejected(
    client: AsyncClient, method: str, path: str, body: dict[str, str] | None, chat_id: int | str
) -> None:
    response = await client.request(method, f"/api/chats/{chat_id}{path}", json=body)

    assert_rejected(response, "path", "chat_id")


@pytest.mark.parametrize(("method", "path", "body"), CHAT_ENDPOINTS)
async def test_largest_possible_chat_id_is_just_missing(
    client: AsyncClient, method: str, path: str, body: dict[str, str] | None
) -> None:
    response = await client.request(method, f"/api/chats/{MAX_ID}{path}", json=body)

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "", None),
        ("POST", "", None),
        ("PATCH", "/1", {"title": "x"}),
        ("DELETE", "/1", None),
        ("GET", "/1/messages", None),
        ("POST", "/1/messages", {"prompt": "x"}),
        ("GET", "/1/suggestions", None),
    ],
)
async def test_every_endpoint_needs_a_sign_in(
    anonymous: AsyncClient, method: str, path: str, body: dict[str, Any] | None
) -> None:
    response = await anonymous.request(method, f"/api/chats{path}", json=body)

    assert response.status_code == 401


# ---------- the list of chats ----------


async def test_list_has_only_the_chats_of_the_user(
    client: AsyncClient, make_user: MakeUser, auth_headers: AuthHeaders
) -> None:
    mine = await create_chat(client)
    stranger = auth_headers(await make_user("stranger"))
    theirs = (await client.post("/api/chats", headers=stranger)).json()["id"]

    assert [chat["id"] for chat in (await client.get("/api/chats")).json()] == [mine]
    assert [chat["id"] for chat in (await client.get("/api/chats", headers=stranger)).json()] == [theirs]


async def test_new_message_moves_a_chat_to_the_top(client: AsyncClient) -> None:
    first, second = await create_chat(client), await create_chat(client)
    before = {chat["id"]: chat for chat in (await client.get("/api/chats")).json()}
    assert list(before) == [second, first]

    await client.post(f"/api/chats/{first}/messages", json={"prompt": "Hi!"})

    after = {chat["id"]: chat for chat in (await client.get("/api/chats")).json()}
    assert list(after) == [first, second]
    assert after[first]["updated_at"] > before[first]["updated_at"]
    assert after[first]["created_at"] == before[first]["created_at"]
    assert after[second] == before[second]


async def test_renaming_does_not_change_the_order(client: AsyncClient) -> None:
    first, second = await create_chat(client), await create_chat(client)

    await client.patch(f"/api/chats/{first}", json={"title": "First"})

    assert [chat["id"] for chat in (await client.get("/api/chats")).json()] == [second, first]


async def test_pages_of_chats_follow_each_other(
    client: AsyncClient, session: AsyncSession, user: UserModel
) -> None:
    moment = datetime.fromisoformat("2026-01-01T00:00:00+00:00")
    # The same moment for all: the order must not depend on luck
    session.add_all([ChatModel(user_id=user.id, title=f"c{n}", updated_at=moment) for n in range(5)])
    await session.commit()

    assert await titles(client) == ["c4", "c3", "c2", "c1", "c0"]
    assert await titles(client, limit=2) == ["c4", "c3"]
    assert await titles(client, limit=2, offset=2) == ["c2", "c1"]
    assert await titles(client, limit=2, offset=4) == ["c0"]
    assert await titles(client, offset=MAX_ID) == []


async def test_list_returns_50_chats_unless_told_otherwise(
    client: AsyncClient, session: AsyncSession, user: UserModel
) -> None:
    session.add_all([ChatModel(user_id=user.id) for _ in range(51)])
    await session.commit()

    assert len(await titles(client)) == 50
    assert len(await titles(client, limit=100)) == 51


@pytest.mark.parametrize(
    ("name", "value"),
    [("limit", 0), ("limit", 101), ("offset", -1), ("offset", MAX_ID + 1), ("offset", 2**63)],
)
async def test_bad_page_of_chats_is_rejected(client: AsyncClient, name: str, value: int) -> None:
    assert_rejected(await client.get("/api/chats", params={name: value}), "query", name)


# ---------- the messages of a chat ----------


async def test_pages_of_messages_go_back_in_time(client: AsyncClient, session: AsyncSession) -> None:
    chat_id, other_id = await create_chat(client), await create_chat(client)
    ids = await add_messages(session, chat_id, 5)
    await add_messages(session, other_id, 1)

    assert await prompts(client, chat_id) == ["q1", "q2", "q3", "q4", "q5"]
    assert await prompts(client, chat_id, limit=2) == ["q4", "q5"]
    assert await prompts(client, chat_id, limit=2, before=ids[3]) == ["q2", "q3"]
    assert await prompts(client, chat_id, limit=2, before=ids[1]) == ["q1"]
    assert await prompts(client, chat_id, before=ids[0]) == []
    assert await prompts(client, chat_id, before=MAX_ID) == ["q1", "q2", "q3", "q4", "q5"]


async def test_message_has_its_id_prompt_and_response(client: AsyncClient, session: AsyncSession) -> None:
    chat_id = await create_chat(client)
    [message_id] = await add_messages(session, chat_id, 1)

    response = await client.get(f"/api/chats/{chat_id}/messages")

    assert response.json() == [{"id": message_id, "prompt": "q1", "response": "a1"}]


async def test_there_are_50_messages_on_a_page_unless_told_otherwise(
    client: AsyncClient, session: AsyncSession
) -> None:
    chat_id = await create_chat(client)
    await add_messages(session, chat_id, 51)

    assert (await prompts(client, chat_id))[0] == "q2"
    assert len(await prompts(client, chat_id, limit=200)) == 51


@pytest.mark.parametrize(
    ("name", "value"),
    [("limit", 0), ("limit", 201), ("before", 0), ("before", MAX_ID + 1), ("before", 2**63)],
)
async def test_bad_page_of_messages_is_rejected(client: AsyncClient, name: str, value: int) -> None:
    chat_id = await create_chat(client)

    response = await client.get(f"/api/chats/{chat_id}/messages", params={name: value})

    assert_rejected(response, "query", name)
