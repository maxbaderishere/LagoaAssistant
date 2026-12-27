"""Health of the server with a database that answers and with one that does not."""

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import make_url

from app.core.db.session import create_engine, create_sessionmaker


async def test_server_with_a_database_is_healthy(anonymous: AsyncClient) -> None:
    response = await anonymous.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize(
    "broken",
    [{"host": "127.0.0.1", "port": 1}, {"database": "missing"}, {"password": "wrong"}],
    ids=["no-server", "no-database", "wrong-password"],
)
async def test_server_without_a_database_is_503(
    app: FastAPI,
    anonymous: AsyncClient,
    database_url: str,
    caplog: pytest.LogCaptureFixture,
    broken: dict[str, str | int],
) -> None:
    url = make_url(database_url).set(**broken)  # type: ignore[arg-type]
    engine = create_engine(url.render_as_string(hide_password=False))
    app.state.sessionmaker = create_sessionmaker(engine)

    response = await anonymous.get("/api/health")
    await engine.dispose()

    assert response.status_code == 503
    assert response.json() == {"status": "database_unavailable"}
    assert "The database does not answer" in caplog.messages
