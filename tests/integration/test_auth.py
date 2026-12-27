"""Registration, sign-in and the signed-in user, through HTTP."""

import asyncio
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from httpx import AsyncClient, Response
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import UserModel
from app.modules.auth.tokens import TokenService
from tests.conftest import SECRET
from tests.integration.conftest import AuthHeaders, MakeUser

PASSWORD = "correct horse battery"
JSON = {"Content-Type": "application/json"}
FORM = {"Content-Type": "application/x-www-form-urlencoded"}


async def register(client: AsyncClient, login: str = "max", password: str = PASSWORD) -> Response:
    return await client.post("/api/auth/register", json={"login": login, "password": password})


async def sign_in(client: AsyncClient, login: str = "max", password: str = PASSWORD) -> Response:
    return await client.post("/api/auth/login", data={"username": login, "password": password})


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---------- registration ----------


async def test_registration_signs_in_right_away(anonymous: AsyncClient) -> None:
    response = await register(anonymous)

    assert response.status_code == 201, response.text
    body = response.json()
    assert set(body) == {"access_token", "token_type", "user"}
    assert body["token_type"] == "bearer"
    assert set(body["user"]) == {"id", "login", "created_at"}
    me = await anonymous.get("/api/auth/me", headers=bearer(body["access_token"]))
    assert me.status_code == 200
    assert me.json() == body["user"]


async def test_password_is_stored_only_as_a_hash(anonymous: AsyncClient, session: AsyncSession) -> None:
    await register(anonymous)

    stored = await session.scalar(select(UserModel.password_hash))
    assert stored is not None
    assert stored.startswith("$argon2id$")
    assert PASSWORD not in stored


async def test_login_ignores_case_and_surrounding_spaces(anonymous: AsyncClient) -> None:
    registered = await register(anonymous, login="  MaX ")
    signed_in = await sign_in(anonymous, login=" mAx\t")

    assert registered.json()["user"]["login"] == "max"
    assert signed_in.status_code == 200, signed_in.text
    assert signed_in.json()["user"] == registered.json()["user"]


@pytest.mark.parametrize("login", ["max", " MAX "])
async def test_taken_login_is_409(anonymous: AsyncClient, user: UserModel, login: str) -> None:
    response = await register(anonymous, login=login)

    assert response.status_code == 409
    assert response.json() == {"detail": "Login is already taken", "code": "login_taken"}


async def test_parallel_registrations_create_one_account(
    anonymous: AsyncClient, session: AsyncSession
) -> None:
    responses = await asyncio.gather(*(register(anonymous) for _ in range(3)))

    assert sorted(response.status_code for response in responses) == [201, 409, 409]
    assert await session.scalar(select(func.count()).select_from(UserModel)) == 1


@pytest.mark.parametrize(
    ("login", "password"),
    [
        ("abc", "8 chars."),
        ("a" * 64, "p" * 128),
        ("  " + "a" * 64 + "  ", PASSWORD),
        ("Женя", "пароль-пароль"),
    ],
    ids=["shortest", "longest", "longest-with-spaces", "not-ascii"],
)
async def test_allowed_login_and_password_work(anonymous: AsyncClient, login: str, password: str) -> None:
    assert (await register(anonymous, login, password)).status_code == 201
    assert (await sign_in(anonymous, login, password)).status_code == 200


@pytest.mark.parametrize(
    ("login", "password", "field"),
    [
        ("ab", PASSWORD, "login"),
        ("  ab  ", PASSWORD, "login"),
        ("a" * 65, PASSWORD, "login"),
        ("m\0x", PASSWORD, "login"),
        (7, PASSWORD, "login"),
        ("max", "7 chars", "password"),
        ("max", "p" * 129, "password"),
    ],
)
async def test_bad_registration_is_422(
    anonymous: AsyncClient, login: object, password: str, field: str
) -> None:
    response = await anonymous.post("/api/auth/register", json={"login": login, "password": password})

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_request"
    assert [error["loc"] for error in body["errors"]] == [["body", field]]


@pytest.mark.parametrize(
    ("content", "field"),
    [
        pytest.param(
            rb'{"login": "max\ud800", "password": "correct horse"}', "login", id="surrogate-in-login"
        ),
        pytest.param(
            rb'{"login": "max", "password": "correct horse\udfff"}', "password", id="surrogate-in-password"
        ),
        pytest.param(rb'{"login": "max\u0000", "password": "correct horse"}', "login", id="nul-in-login"),
    ],
)
async def test_text_that_cannot_be_stored_is_422(anonymous: AsyncClient, content: bytes, field: str) -> None:
    response = await anonymous.post("/api/auth/register", content=content, headers=JSON)

    assert response.status_code == 422
    assert [error["loc"] for error in response.json()["errors"]] == [["body", field]]


async def test_nul_in_a_password_is_kept(anonymous: AsyncClient) -> None:
    assert (await register(anonymous, password="correct\0horse")).status_code == 201

    assert (await sign_in(anonymous, password="correct\0horse")).status_code == 200
    assert (await sign_in(anonymous, password="correct\0other")).status_code == 401


# ---------- sign-in ----------


async def test_sign_in_returns_a_working_token(anonymous: AsyncClient) -> None:
    registered = await register(anonymous)

    response = await sign_in(anonymous)

    assert response.status_code == 200, response.text
    assert response.json()["user"] == registered.json()["user"]
    me = await anonymous.get("/api/auth/me", headers=bearer(response.json()["access_token"]))
    assert me.json() == registered.json()["user"]


async def test_wrong_password_and_unknown_login_look_the_same(anonymous: AsyncClient) -> None:
    await register(anonymous)

    wrong_password = await sign_in(anonymous, password="incorrect horse")
    unknown_login = await sign_in(anonymous, login="nobody")

    assert wrong_password.status_code == unknown_login.status_code == 401
    assert wrong_password.content == unknown_login.content
    assert wrong_password.json() == {"detail": "Invalid login or password", "code": "invalid_credentials"}


@pytest.mark.parametrize("password", [PASSWORD.upper(), f" {PASSWORD}", f"{PASSWORD} "])
async def test_password_is_compared_exactly(anonymous: AsyncClient, password: str) -> None:
    await register(anonymous)

    assert (await sign_in(anonymous, password=password)).status_code == 401


async def test_sign_in_takes_a_form_not_json(anonymous: AsyncClient) -> None:
    response = await anonymous.post("/api/auth/login", json={"username": "max", "password": PASSWORD})

    assert response.status_code == 422


@pytest.mark.parametrize("username", [b"m%00x", b"ab", b"", b"+++++"])
async def test_bad_login_in_the_form_is_422(anonymous: AsyncClient, username: bytes) -> None:
    content = b"username=" + username + b"&password=correct+horse"

    response = await anonymous.post("/api/auth/login", content=content, headers=FORM)

    assert response.status_code == 422
    assert [error["loc"] for error in response.json()["errors"]] == [["body", "username"]]


async def test_surrogate_in_the_form_is_not_a_server_error(anonymous: AsyncClient) -> None:
    content = b"username=max%ED%A0%80&password=correct+horse"

    response = await anonymous.post("/api/auth/login", content=content, headers=FORM)

    assert response.status_code == 401


# ---------- validation never echoes a password ----------


@pytest.mark.parametrize(
    "content",
    [
        b'{"login": "max", "password": "hunter2"}',
        b'{"login": "max", "password": "' + b"hunter2" * 20 + b'"}',
        b'{"login": "x", "password": "hunter2-long-enough"}',
        b'{"password": "hunter2-long-enough"}',
        b'{"login": "max", "password": ["hunter2-long-enough"]}',
        b'{"login": "max", "password": "hunter2-long-enough"',
        b'["hunter2-long-enough"]',
    ],
    ids=["short", "long", "bad-login", "no-login", "list", "broken-json", "not-an-object"],
)
async def test_registration_error_does_not_echo_the_password(anonymous: AsyncClient, content: bytes) -> None:
    response = await anonymous.post("/api/auth/register", content=content, headers=JSON)

    assert response.status_code == 422
    assert "hunter2" not in response.text


@pytest.mark.parametrize(
    "form",
    [
        {"username": "max", "password": "hunter2"},
        {"username": "max", "password": "hunter2" * 20},
        {"username": "x", "password": "hunter2-long-enough"},
        {"password": "hunter2-long-enough"},
    ],
    ids=["short", "long", "bad-login", "no-login"],
)
async def test_sign_in_error_does_not_echo_the_password(anonymous: AsyncClient, form: dict[str, str]) -> None:
    response = await anonymous.post("/api/auth/login", data=form)

    assert response.status_code == 422
    assert "hunter2" not in response.text


# ---------- the signed-in user ----------


def assert_not_authenticated(response: Response) -> None:
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json() == {"detail": "Not authenticated", "code": "not_authenticated"}


async def test_me_is_the_user_of_the_token(
    anonymous: AsyncClient, make_user: MakeUser, auth_headers: AuthHeaders
) -> None:
    await make_user("ann")
    bob = await make_user("bob")

    response = await anonymous.get("/api/auth/me", headers=auth_headers(bob))

    assert response.status_code == 200
    body = response.json()
    assert datetime.fromisoformat(body.pop("created_at")) == bob.created_at
    assert body == {"id": bob.id, "login": "bob"}


@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": "Basic bWF4Om1heA=="}, {"Authorization": "Bearer"}]
)
async def test_request_without_a_token_is_401(anonymous: AsyncClient, headers: dict[str, str]) -> None:
    assert_not_authenticated(await anonymous.get("/api/auth/me", headers=headers))


@pytest.mark.parametrize(
    ("claims", "key", "algorithm"),
    [
        ({"exp": -60}, SECRET, "HS256"),
        ({}, "another-secret-of-the-same-length-ok", "HS256"),
        ({}, "", "none"),
        ({"exp": None}, SECRET, "HS256"),
        ({"sub": "max"}, SECRET, "HS256"),
    ],
    ids=["expired", "other-key", "unsigned", "without-exp", "non-numeric-sub"],
)
async def test_bad_token_is_401(
    anonymous: AsyncClient, user: UserModel, claims: dict[str, int | str | None], key: str, algorithm: str
) -> None:
    payload: dict[str, object] = {"sub": str(user.id), "exp": 60} | claims
    lifetime = payload.pop("exp")
    if isinstance(lifetime, int):
        payload["exp"] = datetime.now(UTC) + timedelta(seconds=lifetime)
    token = jwt.encode(payload, key, algorithm=algorithm)

    assert_not_authenticated(await anonymous.get("/api/auth/me", headers=bearer(token)))


async def test_token_of_a_deleted_user_is_401(
    client: AsyncClient, user: UserModel, session: AsyncSession
) -> None:
    await session.execute(delete(UserModel).where(UserModel.id == user.id))
    await session.commit()

    assert_not_authenticated(await client.get("/api/auth/me"))


async def test_token_outlives_other_sign_ins(anonymous: AsyncClient, tokens: TokenService) -> None:
    first = (await register(anonymous)).json()
    await sign_in(anonymous)

    assert tokens.verify(first["access_token"]) == first["user"]["id"]
    assert (await anonymous.get("/api/auth/me", headers=bearer(first["access_token"]))).status_code == 200
