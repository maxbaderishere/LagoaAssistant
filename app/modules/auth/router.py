"""Endpoints of registration and sign-in."""

from typing import Annotated

from fastapi import APIRouter, Form, status
from pydantic import BaseModel

from app.core.schemas import ErrorResponse
from app.modules.auth.dependencies import AuthServiceDep, CurrentUserDep, TokenServiceDep
from app.modules.auth.models import UserModel
from app.modules.auth.schemas import Login, Password, RegisterRequest, TokenResponse, UserOut
from app.modules.auth.tokens import TokenService
from app.modules.limits.dependencies import ClientAddressDep

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginForm(BaseModel):
    """Form of the OAuth2 password flow, as Swagger's Authorize dialog sends it."""

    username: Login
    password: Password


def _token_response(user: UserModel, tokens: TokenService) -> TokenResponse:
    return TokenResponse(access_token=tokens.issue(user.id), user=UserOut.model_validate(user))


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_409_CONFLICT: {"model": ErrorResponse, "description": "The login is taken"},
        status.HTTP_429_TOO_MANY_REQUESTS: {"model": ErrorResponse},
    },
)
async def register(
    body: RegisterRequest, auth: AuthServiceDep, tokens: TokenServiceDep, address: ClientAddressDep
) -> TokenResponse:
    """Create an account and sign in right away."""
    return _token_response(await auth.register(body.login, body.password, address), tokens)


@router.post(
    "/login",
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse, "description": "Wrong login or password"},
        status.HTTP_429_TOO_MANY_REQUESTS: {"model": ErrorResponse},
    },
)
async def login(
    form: Annotated[LoginForm, Form()],
    auth: AuthServiceDep,
    tokens: TokenServiceDep,
    address: ClientAddressDep,
) -> TokenResponse:
    """Sign in with a login and a password, sent as a form."""
    return _token_response(await auth.login(form.username, form.password, address), tokens)


@router.get("/me", responses={status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}})
async def me(user: CurrentUserDep) -> UserOut:
    """Return the signed-in user."""
    return UserOut.model_validate(user)
