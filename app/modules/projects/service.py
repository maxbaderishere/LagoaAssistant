"""Project key issuance, revocation and authentication."""

import hashlib
import secrets
from dataclasses import dataclass
from http import HTTPStatus

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError
from app.modules.projects.models import ApiKeyModel, ProjectModel
from app.modules.projects.schemas import CreateKey


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: int
    project_id: int
    key_id: int
    models: frozenset[str]
    operations: frozenset[str]


class ProjectNotFoundError(AppError):
    status = HTTPStatus.NOT_FOUND
    code = "project_not_found"


class KeyNotFoundError(AppError):
    status = HTTPStatus.NOT_FOUND
    code = "key_not_found"


def _digest(secret: str) -> bytes:
    # The random value has 256 bits of entropy, so its digest can serve as the lookup index.
    return hashlib.sha256(secret.encode()).digest()


async def authenticate(session: AsyncSession, secret: str) -> Principal | None:
    """Resolve a live key and release the connection before inference."""
    query = (
        select(
            ProjectModel.user_id,
            ApiKeyModel.project_id,
            ApiKeyModel.id,
            ApiKeyModel.models,
            ApiKeyModel.operations,
        )
        .join(ProjectModel, ProjectModel.id == ApiKeyModel.project_id)
        .where(
            ApiKeyModel.secret_hash == _digest(secret),
            ApiKeyModel.revoked_at.is_(None),
            ApiKeyModel.expires_at > func.clock_timestamp(),
        )
    )
    row = (await session.execute(query)).one_or_none()
    await session.commit()
    if row is None:
        return None
    return Principal(row.user_id, row.project_id, row.id, frozenset(row.models), frozenset(row.operations))


async def require_owner(session: AsyncSession, user_id: int, project_id: int) -> None:
    project = await session.scalar(
        select(ProjectModel.id).where(ProjectModel.id == project_id, ProjectModel.user_id == user_id)
    )
    if project is None:
        raise ProjectNotFoundError("Project not found")


async def issue(session: AsyncSession, project_id: int, body: CreateKey) -> tuple[ApiKeyModel, str]:
    secret = "lg_" + secrets.token_urlsafe(32)
    key = ApiKeyModel(
        project_id=project_id,
        name=body.name,
        secret_hash=_digest(secret),
        models=sorted(body.models),
        operations=sorted(body.operations),
        expires_at=body.expires_at,
    )
    session.add(key)
    await session.commit()
    return key, secret


async def revoke(session: AsyncSession, project_id: int, key_id: int) -> None:
    statement = (
        update(ApiKeyModel)
        .where(ApiKeyModel.project_id == project_id, ApiKeyModel.id == key_id)
        .values(revoked_at=func.coalesce(ApiKeyModel.revoked_at, func.now()))
        .returning(ApiKeyModel.id)
    )
    if await session.scalar(statement) is None:
        raise KeyNotFoundError("Key not found")
    await session.commit()
