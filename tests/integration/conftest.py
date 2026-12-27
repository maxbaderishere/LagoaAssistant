"""Shared fixtures: a real PostgreSQL with the migrated schema, the app and fake AI models."""

import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema
from testcontainers.community.postgres import PostgresContainer

from app.core.config import AISettings, AppSettings, HelperModelSpec, LimitSettings
from app.core.db.base import Base
from app.core.db.session import create_sessionmaker
from app.infrastructure.ai.registry import ModelInfo, ModelRegistry
from app.modules.auth.models import UserModel
from app.modules.auth.tokens import TokenService
from app.modules.limits.service import LimitService
from tests.fakes import FakeAI

type Headers = dict[str, str]
type MakeUser = Callable[[str], Awaitable[UserModel]]
type AuthHeaders = Callable[[UserModel], Headers]


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """The database of TEST_DATABASE_URL, or a container started for this run."""
    if url := os.environ.get("TEST_DATABASE_URL"):
        yield url
        return
    with PostgresContainer("postgres:17-alpine", driver="asyncpg") as postgres:
        yield postgres.get_connection_url()


def alembic_config(connection: Connection) -> Config:
    """Return Alembic's settings for running migrations through this connection."""
    config = Config("alembic.ini")
    config.attributes["connection"] = connection
    return config


@pytest.fixture(scope="session")
def make_engine(database_url: str) -> Callable[[str], AsyncEngine]:
    """Create engines that work in one schema, so a shared database is never touched outside it."""

    def make(schema: str) -> AsyncEngine:
        return create_async_engine(
            database_url,
            connect_args={"server_settings": {"search_path": schema, "synchronous_commit": "off"}},
        )

    return make


@pytest.fixture(scope="session")
async def engine(make_engine: Callable[[str], AsyncEngine]) -> AsyncIterator[AsyncEngine]:
    """An engine whose schema was made by the migrations, not by ``create_all``."""
    schema = f"test_{uuid4().hex}"
    engine = make_engine(schema)
    async with engine.begin() as connection:
        await connection.execute(CreateSchema(schema))
        await connection.run_sync(lambda sync: command.upgrade(alembic_config(sync), "head"))
    yield engine
    async with engine.begin() as connection:
        await connection.execute(DropSchema(schema, cascade=True))
    await engine.dispose()


@pytest.fixture
async def sessions(engine: AsyncEngine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """The session factory over tables that are empty when the test starts."""
    async with engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {', '.join(Base.metadata.tables)} RESTART IDENTITY"))
    yield create_sessionmaker(engine)


@pytest.fixture
async def session(sessions: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    """A session for a test to prepare or inspect data."""
    async with sessions() as session:
        yield session


@pytest.fixture
def chat_ai() -> FakeAI:
    """The model of the chats, registered as ``fake``."""
    return FakeAI()


@pytest.fixture
def helper_ai() -> FakeAI:
    """The model of every helper role: titles, quick replies and summaries."""
    return FakeAI("Helper text")


@pytest.fixture
def registry(chat_ai: FakeAI, helper_ai: FakeAI) -> ModelRegistry:
    helper = HelperModelSpec(provider="ollama", model="helper")
    registry = ModelRegistry("fake", {"title": helper, "quick_replies": helper, "summary": helper})
    registry.add_chat_model(ModelInfo("fake", "Fake", "groq"), chat_ai)
    registry.add_helper("title", helper_ai)
    registry.add_helper("quick_replies", helper_ai)
    registry.add_helper("summary", helper_ai)
    return registry


@pytest.fixture
def ai_settings() -> AISettings:
    """Small numbers, so a test needs few messages. A test may change the fields."""
    return AISettings(_env_file=None, keep_last=2, summarise_every=3)


@pytest.fixture
def limit_settings() -> LimitSettings:
    """The default limits. A test may change the fields."""
    return LimitSettings(_env_file=None)


@pytest.fixture
def limits(session: AsyncSession, limit_settings: LimitSettings) -> LimitService:
    return LimitService(session, limit_settings)


@pytest.fixture
def app(
    sessions: async_sessionmaker[AsyncSession],
    registry: ModelRegistry,
    ai_settings: AISettings,
    limit_settings: LimitSettings,
    tokens: TokenService,
) -> FastAPI:
    """The real application with test services in its state; the lifespan does not run."""
    from main import create_app

    app = create_app(AppSettings(_env_file=None))
    app.state.sessionmaker = sessions
    app.state.models = registry
    app.state.ai_settings = ai_settings
    app.state.limit_settings = limit_settings
    app.state.tokens = tokens
    return app


@pytest.fixture
async def anonymous(app: FastAPI) -> AsyncIterator[AsyncClient]:
    """An HTTP client that is not signed in."""
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        yield client


@pytest.fixture
def make_user(session: AsyncSession) -> MakeUser:
    """Add a user straight to the database: hashing a password is slow on purpose."""

    async def make(login: str) -> UserModel:
        user = UserModel(login=login, password_hash="not-a-hash")
        session.add(user)
        await session.commit()
        return user

    return make


@pytest.fixture
def auth_headers(tokens: TokenService) -> AuthHeaders:
    return lambda user: {"Authorization": f"Bearer {tokens.issue(user.id)}"}


@pytest.fixture
async def user(make_user: MakeUser) -> UserModel:
    return await make_user("max")


@pytest.fixture
async def client(app: FastAPI, user: UserModel, auth_headers: AuthHeaders) -> AsyncIterator[AsyncClient]:
    """An HTTP client signed in as ``user``."""
    async with AsyncClient(
        transport=ASGITransport(app), base_url="http://test", headers=auth_headers(user)
    ) as client:
        yield client
