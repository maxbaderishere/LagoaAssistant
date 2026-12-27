"""The application as the server runs it: startup, shutdown, routes and CORS."""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import jwt
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AISettings, AppSettings
from app.infrastructure.ai import registry as registry_module
from app.infrastructure.ai.registry import ModelInfo, ModelRegistry
from tests.fakes import FakeAI
from tests.settings import SECRET, isolate_settings

FRONT_END = "http://localhost:5173"

type CreateApp = Callable[..., FastAPI]


@pytest.fixture
def create_app() -> CreateApp:
    from main import create_app

    return lambda *origins: create_app(AppSettings(_env_file=None, cors_origins=list(origins)))


def client_of(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app), base_url="http://test")


# ---------- lifespan ----------


class Purge:
    """Stands in for the removal of old counters, which would touch the tables of a shared database."""

    def __init__(self) -> None:
        self.sessions: async_sessionmaker[AsyncSession] | None = None
        self.started = asyncio.Event()
        self.cancelled = False

    async def __call__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise


@pytest.fixture
def purge(monkeypatch: pytest.MonkeyPatch) -> Purge:
    purge = Purge()
    monkeypatch.setattr("main.purge_forever", purge)
    return purge


@pytest.fixture
def server(
    create_app: CreateApp, purge: Purge, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, database_url: str
) -> FastAPI:
    """An application whose environment has the required settings and a Groq key; Ollama does not run."""

    async def no_models(_: str) -> frozenset[str]:
        return frozenset()

    monkeypatch.setattr(registry_module, "list_local_models", no_models)
    isolate_settings(monkeypatch, tmp_path)
    monkeypatch.setenv("JWT_SECRET", SECRET)
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("GROQ_API_KEY", "key")
    return create_app()


async def test_started_server_answers_from_its_database_and_models(server: FastAPI) -> None:
    async with server.router.lifespan_context(server), client_of(server) as http:
        health = await http.get("/api/health")
        models = await http.get("/api/models")

    assert health.status_code == 200, health.text
    assert "qwen/qwen3.8-27b" in models.text
    assert "gemini" not in models.text


async def test_services_follow_the_environment(server: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ACCESS_TOKEN_MINUTES", "3")
    monkeypatch.setenv("MESSAGES_PER_DAY", "7")
    monkeypatch.setenv("KEEP_LAST", "4")

    async with server.router.lifespan_context(server):
        token = server.state.tokens.issue(1)
        assert server.state.limit_settings.messages_per_day == 7
        assert server.state.ai_settings.keep_last == 4

    payload = jwt.decode(token, SECRET, algorithms=["HS256"])
    assert payload["exp"] - time.time() == pytest.approx(3 * 60, abs=30)


async def test_old_counters_are_purged_until_the_shutdown(server: FastAPI, purge: Purge) -> None:
    async with server.router.lifespan_context(server):
        await asyncio.wait_for(purge.started.wait(), 5)
        assert purge.sessions is server.state.sessionmaker
        assert not purge.cancelled

    assert purge.cancelled


async def test_shutdown_closes_the_connections(server: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    ai = FakeAI()
    registry = ModelRegistry("fake", {})
    registry.add_chat_model(ModelInfo("fake", "Fake", "groq"), ai)
    disposed: list[object] = []

    async def create_registry(_: AISettings) -> ModelRegistry:
        return registry

    monkeypatch.setattr("main.create_registry", create_registry)

    async with server.router.lifespan_context(server):
        engine = server.state.sessionmaker.kw["bind"]
        event.listen(engine.sync_engine, "engine_disposed", disposed.append)
        assert server.state.models is registry
        assert not ai.closed

    assert ai.closed
    assert disposed == [engine.sync_engine]


@pytest.mark.parametrize("name", ["JWT_SECRET", "DATABASE_URL"])
async def test_server_does_not_start_without_a_required_setting(
    server: FastAPI, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.delenv(name)

    with pytest.raises(ValidationError, match=name.lower()):
        async with server.router.lifespan_context(server):
            pass


# ---------- routes ----------


@pytest.mark.parametrize(
    "path", ["/api/auth/login", "/api/chats", "/api/models", "/api/usage", "/api/health"]
)
def test_every_module_is_connected(create_app: CreateApp, path: str) -> None:
    assert path in create_app().openapi()["paths"]


async def test_errors_of_the_application_are_handled(anonymous: AsyncClient) -> None:
    response = await anonymous.get("/api/chats")

    assert response.status_code == 401
    assert response.json()["code"] == "not_authenticated"


# ---------- CORS ----------


async def test_front_end_may_send_a_token(create_app: CreateApp) -> None:
    async with client_of(create_app(FRONT_END)) as http:
        response = await http.options(
            "/api/chats",
            headers={
                "Origin": FRONT_END,
                "Access-Control-Request-Method": "DELETE",
                "Access-Control-Request-Headers": "authorization",
            },
        )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == FRONT_END
    assert "DELETE" in response.headers["access-control-allow-methods"]
    assert "authorization" in response.headers["access-control-allow-headers"].lower()


async def test_front_end_may_read_when_to_retry(create_app: CreateApp) -> None:
    async with client_of(create_app(FRONT_END)) as http:
        response = await http.get("/openapi.json", headers={"Origin": FRONT_END})

    assert response.headers["access-control-allow-origin"] == FRONT_END
    assert response.headers["access-control-expose-headers"] == "Retry-After"


@pytest.mark.parametrize("origins", [[FRONT_END], []])
async def test_other_origins_are_not_allowed(create_app: CreateApp, origins: list[str]) -> None:
    async with client_of(create_app(*origins)) as http:
        response = await http.get("/openapi.json", headers={"Origin": "https://evil.example"})

    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


# ---------- size of a request ----------


async def test_huge_body_is_refused_before_it_is_read(anonymous: AsyncClient) -> None:
    pieces = 0

    async def body() -> AsyncIterator[bytes]:
        nonlocal pieces
        for _ in range(100):
            pieces += 1
            yield b"x" * 100_000

    response = await anonymous.post("/api/auth/register", content=body())

    assert response.status_code == 413
    assert pieces < 15
