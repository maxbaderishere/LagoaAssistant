"""Endpoint that shows the user their limits."""

from fastapi import APIRouter, status

from app.core.schemas import ErrorResponse
from app.modules.auth.dependencies import CurrentUserDep
from app.modules.limits.dependencies import LimitServiceDep
from app.modules.limits.schemas import UsageOut

router = APIRouter(prefix="/api/usage", tags=["usage"])


@router.get("", responses={status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}})
async def usage(user: CurrentUserDep, limits: LimitServiceDep) -> UsageOut:
    """Return how much of the day's messages and tokens the user has used."""
    return UsageOut.model_validate(await limits.usage(user.id))
