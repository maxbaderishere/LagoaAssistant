"""How application errors and wrong requests are answered."""

import logging
from collections.abc import AsyncIterator
from http import HTTPStatus

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel

from app.core.exception_handlers import register_exception_handlers
from app.core.exceptions import (
    AnswerInProgressError,
    AppError,
    ChatNotFoundError,
    ClientClosedRequestError,
    EmptyAnswerError,
    InvalidCredentialsError,
    LoginTakenError,
    ModelError,
    ModelQuotaError,
    ModelRefusedError,
    ModelUnavailableError,
    NoModelsError,
    NotAuthenticatedError,
    ServiceBudgetError,
    TokenBudgetError,
    TooManyAttemptsError,
    TooManyRequestsError,
    UnknownModelError,
)
from app.core.schemas import MAX_ID, PathId, StorableText

LOGGER = "app.core.exception_handlers"


class Credentials(BaseModel):
    login: StorableText
    password: int


class Failing:
    """An application whose ``/fail`` raises ``error``."""

    def __init__(self) -> None:
        self.error: Exception = AppError("Not set")
        self.app = FastAPI()
        register_exception_handlers(self.app)

        @self.app.get("/fail")
        async def fail() -> None:
            raise self.error

        @self.app.post("/login")
        async def login(credentials: Credentials) -> None: ...

        @self.app.get("/items/{item_id}")
        async def item(item_id: PathId) -> int:
            return item_id


@pytest.fixture
def failing() -> Failing:
    return Failing()


@pytest.fixture
async def http(failing: Failing) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(failing.app), base_url="http://test") as http:
        yield http


# ---------- application errors ----------


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (AppError("Oops"), 500, "internal_error"),
        (NotAuthenticatedError("Oops"), 401, "not_authenticated"),
        (InvalidCredentialsError("Oops"), 401, "invalid_credentials"),
        (LoginTakenError("Oops"), 409, "login_taken"),
        (ChatNotFoundError("Oops"), 404, "chat_not_found"),
        (ClientClosedRequestError("Oops"), 499, "client_closed_request"),
        (TooManyRequestsError("Oops", 5), 429, "too_many_requests"),
        (TooManyAttemptsError("Oops", 5), 429, "too_many_attempts"),
        (TokenBudgetError("Oops", 5), 429, "token_budget_exceeded"),
        (AnswerInProgressError("Oops", 5), 429, "answer_in_progress"),
        (ServiceBudgetError("Oops", 5), 503, "service_budget_exceeded"),
        (UnknownModelError("Oops"), 400, "unknown_model"),
        (NoModelsError("Oops"), 503, "no_models"),
        (ModelError("Oops"), 502, "model_error"),
        (ModelUnavailableError("Oops"), 503, "model_unavailable"),
        (ModelQuotaError("Oops"), 503, "model_quota_exceeded"),
        (ModelRefusedError("Oops"), 422, "model_refused"),
        (EmptyAnswerError("Oops"), 502, "empty_answer"),
    ],
    ids=lambda value: type(value).__name__ if isinstance(value, Exception) else None,
)
async def test_error_decides_the_status_and_the_code(
    failing: Failing, http: AsyncClient, error: AppError, status: int, code: str
) -> None:
    failing.error = error

    response = await http.get("/fail")

    assert response.status_code == status
    assert response.json() == {"detail": "Oops", "code": code}


@pytest.mark.parametrize("error_class", [TooManyRequestsError, TokenBudgetError, ServiceBudgetError])
async def test_limit_errors_tell_when_to_retry(
    failing: Failing, http: AsyncClient, error_class: type[TooManyRequestsError]
) -> None:
    failing.error = error_class("Wait", retry_after=42)

    assert (await http.get("/fail")).headers["retry-after"] == "42"


async def test_only_a_missing_token_asks_for_a_bearer(failing: Failing, http: AsyncClient) -> None:
    failing.error = NotAuthenticatedError("Sign in")
    assert (await http.get("/fail")).headers["www-authenticate"] == "Bearer"

    failing.error = InvalidCredentialsError("Wrong password")
    response = await http.get("/fail")
    assert "www-authenticate" not in response.headers
    assert "retry-after" not in response.headers


async def test_cause_of_a_model_error_is_logged_but_not_sent(
    failing: Failing, http: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    failing.error = ModelUnavailableError("Groq could not answer")
    failing.error.__cause__ = OSError("connection to 10.0.0.1 refused")

    with caplog.at_level(logging.WARNING, LOGGER):
        response = await http.get("/fail")

    assert "10.0.0.1" not in response.text
    assert caplog.messages == ["ModelUnavailableError: connection to 10.0.0.1 refused"]


async def test_spent_budget_of_the_service_is_logged(
    failing: Failing, http: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    failing.error = ServiceBudgetError("The day's tokens are spent", 5)

    with caplog.at_level(logging.WARNING, LOGGER):
        await http.get("/fail")

    assert caplog.messages == ["ServiceBudgetError: The day's tokens are spent"]


async def test_mistakes_of_users_are_not_logged(
    failing: Failing, http: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    failing.error = InvalidCredentialsError("Wrong password")

    with caplog.at_level(logging.DEBUG, LOGGER):
        await http.get("/fail")

    assert caplog.messages == []


@pytest.mark.parametrize(("method", "path", "status"), [("GET", "/nowhere", 404), ("PUT", "/fail", 405)])
async def test_unknown_route_is_answered_like_every_error(
    http: AsyncClient, method: str, path: str, status: int
) -> None:
    response = await http.request(method, path)

    assert response.status_code == status
    assert set(response.json()) == {"detail", "code"}


# ---------- wrong requests ----------


async def test_validation_error_tells_the_field_but_not_the_value(http: AsyncClient) -> None:
    response = await http.post("/login", json={"login": "max", "password": "hunter2"})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_CONTENT
    body = response.json()
    assert body["detail"] == "Invalid request"
    assert body["code"] == "invalid_request"
    (issue,) = body["errors"]
    assert issue["loc"] == ["body", "password"]
    assert "integer" in issue["msg"]
    assert "hunter2" not in response.text


async def test_every_wrong_field_is_listed(http: AsyncClient) -> None:
    response = await http.post("/login", json={})

    assert [issue["loc"] for issue in response.json()["errors"]] == [["body", "login"], ["body", "password"]]


async def test_broken_json_is_a_validation_error(http: AsyncClient) -> None:
    response = await http.post("/login", content='{"login": ', headers={"content-type": "application/json"})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_CONTENT
    assert response.json()["code"] == "invalid_request"


@pytest.mark.parametrize(
    "character",
    [
        pytest.param("\\u0000", id="nul"),
        pytest.param(
            "\\ud800",
            id="lone-surrogate",
        ),
    ],
)
async def test_text_postgres_cannot_store_is_refused(http: AsyncClient, character: str) -> None:
    response = await http.post(
        "/login",
        content=f'{{"login": "a{character}", "password": 1}}',
        headers={"content-type": "application/json"},
    )

    assert response.status_code == HTTPStatus.UNPROCESSABLE_CONTENT
    assert response.json()["errors"][0]["loc"] == ["body", "login"]


@pytest.mark.parametrize(
    ("item_id", "status"), [(0, 422), (-1, 422), (1, 200), (MAX_ID, 200), (MAX_ID + 1, 422)]
)
async def test_id_must_fit_the_column(http: AsyncClient, item_id: int, status: int) -> None:
    assert (await http.get(f"/items/{item_id}")).status_code == status
