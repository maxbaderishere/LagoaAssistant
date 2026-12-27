"""FastAPI application of Lagoa: creates the services and connects the modules."""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.body_limit import RequestBodyLimitMiddleware

from app.api.openai.catalog import coding_route
from app.api.openai.errors import OpenAIMiddleware
from app.api.openai.router import router as openai_router
from app.core.config import AISettings, AppSettings, AuthSettings, DatabaseSettings, LimitSettings, from_env
from app.core.db.session import create_engine, create_sessionmaker
from app.core.exception_handlers import register_exception_handlers
from app.infrastructure.ai.registry import create_registry
from app.modules.auth.router import router as auth_router
from app.modules.auth.tokens import TokenService
from app.modules.chats.router import router as chats_router
from app.modules.health.router import router as health_router
from app.modules.limits.cleanup import purge_forever
from app.modules.limits.router import router as usage_router
from app.modules.models.router import router as models_router
from app.modules.projects.router import router as projects_router

MAX_BODY_SIZE = 1_000_000
"""Largest request body in bytes. The body is read before the token is checked, so anyone can send one."""


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Create the services on startup and close their connections on shutdown.

    The tables must exist already: ``alembic upgrade head`` runs before the server.
    """
    auth = from_env(AuthSettings)
    ai = from_env(AISettings)
    engine = create_engine(from_env(DatabaseSettings).database_url.get_secret_value())
    registry = await create_registry(ai)

    app.state.sessionmaker = create_sessionmaker(engine)
    app.state.tokens = TokenService(
        auth.jwt_secret.get_secret_value(), timedelta(minutes=auth.access_token_minutes)
    )
    app.state.ai_settings = ai
    app.state.limit_settings = from_env(LimitSettings)
    app.state.models = registry
    coding = coding_route(ai, registry)
    app.state.coding = coding

    cleanup = asyncio.create_task(purge_forever(app.state.sessionmaker))
    try:
        yield
    finally:
        cleanup.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await cleanup
        if coding:
            await coding.provider.close()
        await registry.close()
        await engine.dispose()


def create_app(settings: AppSettings) -> FastAPI:
    """Create the application with every router; its services are created by the lifespan."""
    app = FastAPI(
        title="Lagoa",
        description="Chat with cloud and local AI models.",
        lifespan=lifespan,
        # Swagger keeps the token after a page reload
        swagger_ui_parameters={"persistAuthorization": True},
    )
    app.add_middleware(RequestBodyLimitMiddleware, max_body_size=MAX_BODY_SIZE)
    app.add_middleware(OpenAIMiddleware)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["Retry-After"],
        )
    register_exception_handlers(app)
    for router in (
        auth_router,
        chats_router,
        models_router,
        usage_router,
        health_router,
        projects_router,
        openai_router,
    ):
        app.include_router(router)
    return app


app = create_app(AppSettings())
