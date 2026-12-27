"""Bodies of the sign-in endpoints."""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from app.core.schemas import StorableText
from app.modules.auth.models import LOGIN_MAX_LENGTH


def normalize_login(value: object) -> object:
    """Ignore surrounding spaces and letter case, so "Max" and "max " are one account."""
    return value.strip().lower() if isinstance(value, str) else value


Login = Annotated[
    StorableText, BeforeValidator(normalize_login), Field(min_length=3, max_length=LOGIN_MAX_LENGTH)
]
Password = Annotated[str, Field(min_length=8, max_length=128)]


class RegisterRequest(BaseModel):
    """A new account."""

    login: Login
    password: Password


class UserOut(BaseModel):
    """A user as the API shows them, without the password hash."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    login: str
    created_at: datetime


class TokenResponse(BaseModel):
    """Access token returned after registration or sign-in."""

    access_token: str
    token_type: str = "bearer"  # noqa: S105  the scheme, not a secret
    user: UserOut
