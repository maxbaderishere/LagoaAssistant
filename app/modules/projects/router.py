"""Project and API key management with the owner's user token."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import select

from app.core.dependencies import DbDep
from app.core.schemas import ErrorResponse, PathId
from app.modules.auth.dependencies import CurrentUserDep
from app.modules.projects import service
from app.modules.projects.models import ApiKeyModel, ProjectModel
from app.modules.projects.schemas import CreateKey, CreateProject, IssuedKey, KeyOut, ProjectOut

router = APIRouter(
    prefix="/api/projects",
    tags=["projects"],
    responses={status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}},
)


async def owned_project(project_id: PathId, user: CurrentUserDep, session: DbDep) -> int:
    await service.require_owner(session, user.id, project_id)
    return project_id


OwnedProjectDep = Annotated[int, Depends(owned_project)]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_project(body: CreateProject, user: CurrentUserDep, session: DbDep) -> ProjectOut:
    """Create a project for the signed-in user."""
    project = ProjectModel(name=body.name, user_id=user.id)
    session.add(project)
    await session.commit()
    return ProjectOut.model_validate(project)


@router.get("")
async def list_projects(user: CurrentUserDep, session: DbDep) -> list[ProjectOut]:
    """Return projects owned by this account."""
    query = select(ProjectModel).where(ProjectModel.user_id == user.id).order_by(ProjectModel.id)
    return [ProjectOut.model_validate(project) for project in await session.scalars(query)]


@router.post("/{project_id}/keys", status_code=status.HTTP_201_CREATED)
async def create_key(
    project_id: OwnedProjectDep, body: CreateKey, session: DbDep, response: Response
) -> IssuedKey:
    """Issue a bearer key. This is the only response that includes its secret."""
    key, secret = await service.issue(session, project_id, body)
    response.headers["Cache-Control"] = "no-store"
    return IssuedKey(**KeyOut.model_validate(key).model_dump(), secret=secret)


@router.get("/{project_id}/keys")
async def list_keys(project_id: OwnedProjectDep, session: DbDep) -> list[KeyOut]:
    """List key metadata, including revoked and expired keys."""
    query = select(ApiKeyModel).where(ApiKeyModel.project_id == project_id).order_by(ApiKeyModel.id)
    return [KeyOut.model_validate(key) for key in await session.scalars(query)]


@router.delete("/{project_id}/keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_key(project_id: OwnedProjectDep, key_id: PathId, session: DbDep) -> None:
    """Revoke a key immediately."""
    await service.revoke(session, project_id, key_id)
