"""Endpoint that tells whether the server and its database work."""

import logging
from typing import Literal

from fastapi import APIRouter, Response, status
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.dependencies import DbDep

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/health", tags=["health"])


class HealthResponse(BaseModel):
    """State of the server."""

    status: Literal["ok", "database_unavailable"]


@router.get("", responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": HealthResponse}})
async def health(session: DbDep, response: Response) -> HealthResponse:
    """Answer 200 when the database answers, 503 otherwise."""
    try:
        await session.execute(text("SELECT 1"))
    except SQLAlchemyError, OSError:
        logger.exception("The database does not answer")
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthResponse(status="database_unavailable")
    return HealthResponse(status="ok")
