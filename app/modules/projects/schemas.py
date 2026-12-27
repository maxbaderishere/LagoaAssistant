"""Project management request bodies and the public fields of issued keys."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, FutureDatetime

from app.core.schemas import StorableText
from app.modules.projects.models import NAME_LENGTH


def _trim(value: object) -> object:
    return value.strip() if isinstance(value, str) else value


Name = Annotated[StorableText, BeforeValidator(_trim), Field(min_length=1, max_length=NAME_LENGTH)]


class CreateProject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    created_at: datetime


class CreateKey(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    models: frozenset[Literal["coding"]] = frozenset({"coding"})
    operations: frozenset[Literal["models", "chat.completions"]] = Field(
        default=frozenset({"models", "chat.completions"}), min_length=1
    )
    expires_at: Annotated[AwareDatetime, FutureDatetime] = Field(
        default_factory=lambda: datetime.now(UTC) + timedelta(days=90)
    )


class KeyOut(ProjectOut):
    models: list[str]
    operations: list[str]
    expires_at: datetime
    revoked_at: datetime | None


class IssuedKey(KeyOut):
    secret: str = Field(repr=False)
