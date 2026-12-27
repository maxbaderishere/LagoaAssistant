"""JWT management, isolation, grant checks and the client key lifecycle."""

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import UserModel
from app.modules.projects.models import ApiKeyModel
from app.modules.projects.service import Principal, authenticate
from tests.integration.conftest import AuthHeaders, MakeUser

PROJECTS = "/api/projects"


async def create_project(client: AsyncClient) -> int:
    response = await client.post(PROJECTS, json={"name": " IDE "})
    assert response.status_code == 201, response.text
    assert response.json()["name"] == "IDE"
    project_id: int = response.json()["id"]
    return project_id


async def test_key_lifecycle(client: AsyncClient, session: AsyncSession, user: UserModel) -> None:
    project = await create_project(client)
    path = f"{PROJECTS}/{project}/keys"
    response = await client.post(path, json={"name": "editor", "operations": ["models"]})
    assert response.status_code == 201, response.text
    assert response.headers["Cache-Control"] == "no-store"
    metadata = response.json()
    secret = metadata.pop("secret")
    key_id = metadata["id"]
    stored = await session.get(ApiKeyModel, key_id)
    assert stored is not None
    assert secret.encode() != stored.secret_hash
    assert (await client.get(path)).json() == [metadata]
    assert await authenticate(session, secret) == Principal(
        user.id, project, key_id, frozenset({"coding"}), frozenset({"models"})
    )
    assert not session.in_transaction()
    assert await authenticate(session, secret + "a") is None
    bearer = {"Authorization": f"Bearer {secret}"}
    assert (await client.get(path, headers=bearer)).status_code == 401
    assert (await client.delete(f"{path}/{key_id}")).status_code == 204
    assert (await client.delete(f"{path}/{key_id}")).status_code == 204
    assert (await client.get(path)).json()[0]["revoked_at"] is not None
    assert await authenticate(session, secret) is None


async def test_project_isolation(
    client: AsyncClient, make_user: MakeUser, auth_headers: AuthHeaders, session: AsyncSession
) -> None:
    project = await create_project(client)
    path = f"{PROJECTS}/{project}/keys"
    key = (await client.post(path, json={"name": "editor"})).json()
    other = auth_headers(await make_user("ann"))
    assert (await client.get(PROJECTS, headers=other)).json() == []
    assert (await client.get(PROJECTS)).json()[0]["id"] == project
    assert (await client.get(path, headers=other)).status_code == 404
    assert (await client.post(path, headers=other, json={"name": "copy"})).status_code == 404
    revoke = f"{path}/{key['id']}"
    assert (await client.delete(revoke, headers=other)).status_code == 404
    second = await create_project(client)
    assert (await client.delete(f"{PROJECTS}/{second}/keys/{key['id']}")).status_code == 404
    assert await authenticate(session, key["secret"]) is not None


async def test_expiry_and_empty_model_grant(client: AsyncClient, session: AsyncSession) -> None:
    project = await create_project(client)
    path = f"{PROJECTS}/{project}/keys"
    expires = datetime.now(UTC) + timedelta(hours=1)
    body = {"name": "list only", "models": [], "operations": ["models"], "expires_at": expires.isoformat()}
    key = (await client.post(path, json=body)).json()
    principal = await authenticate(session, key["secret"])
    assert principal is not None
    assert principal.models == frozenset()
    await session.execute(
        update(ApiKeyModel)
        .where(ApiKeyModel.id == key["id"])
        .values(expires_at=datetime.now(UTC) - timedelta(days=1))
    )
    await session.commit()
    assert await authenticate(session, key["secret"]) is None


@pytest.mark.parametrize(
    "fields",
    [
        {"operations": ["admin"]},
        {"operations": []},
        {"models": ["private"]},
        {"expires_at": "2020-01-01T00:00:00Z"},
        {"expires_at": "2099-01-01T00:00:00"},
        {"name": " "},
        {"name": "invalid\0"},
        {"user_id": 2},
    ],
)
async def test_invalid_key_request(client: AsyncClient, fields: dict[str, object]) -> None:
    project = await create_project(client)
    path = f"{PROJECTS}/{project}/keys"
    response = await client.post(path, json={"name": "editor", **fields})
    assert response.status_code == 422
    assert (await client.get(path)).json() == []
