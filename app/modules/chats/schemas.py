"""Bodies of the chat endpoints."""

from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

from app.core.schemas import StorableText
from app.modules.chats.models import TITLE_MAX_LENGTH

MAX_PROMPT_LENGTH = 16_000
"""Longest question, about 4000 tokens: the user pays for it again with every later question."""


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return value


def _collapse_spaces(value: object) -> object:
    return " ".join(value.split()) if isinstance(value, str) else value


class PromptRequest(BaseModel):
    """A question for the assistant and, optionally, the model to answer it."""

    prompt: Annotated[StorableText, Field(max_length=MAX_PROMPT_LENGTH), AfterValidator(_not_blank)]
    model: Annotated[StorableText, Field(max_length=200)] | None = None


class ChatRename(BaseModel):
    """New title of a chat; a title of only spaces counts as empty."""

    title: Annotated[
        StorableText, BeforeValidator(_collapse_spaces), Field(min_length=1, max_length=TITLE_MAX_LENGTH)
    ]


class ChatOut(BaseModel):
    """A chat in the user's list. ``title`` is null until the first message names it."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str | None
    created_at: datetime
    updated_at: datetime


class MessageOut(BaseModel):
    """One exchange of a chat."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    prompt: str
    response: str


class AnswerResponse(BaseModel):
    """The model's answer, which model wrote it, and the updated chat."""

    answer: str
    model: str
    chat: ChatOut


class SuggestionsResponse(BaseModel):
    """Short replies the user can send with one tap; empty if there are none."""

    suggestions: list[str]
