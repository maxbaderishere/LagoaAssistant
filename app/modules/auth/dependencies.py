"""FastAPI dependencies of sign-in: who sends the request, and the services."""

from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import OAuth2PasswordBearer

from app.core.dependencies import DbDep
from app.core.exceptions import NotAuthenticatedError
from app.modules.auth.models import UserModel
from app.modules.auth.service import AuthService
from app.modules.auth.tokens import TokenService
from app.modules.limits.dependencies import LimitServiceDep

# Swagger's Authorize dialog posts the login and the password here
_bearer = OAuth2PasswordBearer(tokenUrl="/api/auth/login", auto_error=False)


def get_token_service(request: Request) -> TokenService:
    """Return the token service created at startup."""
    tokens: TokenService = request.app.state.tokens
    return tokens


def get_auth_service(session: DbDep, limits: LimitServiceDep) -> AuthService:
    """Return the sign-in service for the request's session."""
    return AuthService(session, limits)


TokenServiceDep = Annotated[TokenService, Depends(get_token_service)]
AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


async def get_current_user(
    token: Annotated[str | None, Depends(_bearer)], tokens: TokenServiceDep, auth: AuthServiceDep
) -> UserModel:
    """Return the user from the ``Authorization: Bearer`` header.

    Raises:
        NotAuthenticatedError: The token is missing, invalid or expired, or its user is gone.
    """
    if token is None:
        raise NotAuthenticatedError("Not authenticated")
    return await auth.user(tokens.verify(token))


CurrentUserDep = Annotated[UserModel, Depends(get_current_user)]
