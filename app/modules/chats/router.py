"""Endpoints of the chats: the list, the messages, questions and quick replies."""

from functools import partial
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Query, Request, status

from app.core.cancellation import wait_for_disconnect
from app.core.schemas import MAX_ID, ErrorResponse, PathId
from app.modules.auth.dependencies import CurrentUserDep
from app.modules.chats.dependencies import AnswerServiceDep, ChatServiceDep, MemoryKeeperDep
from app.modules.chats.schemas import (
    AnswerResponse,
    ChatOut,
    ChatRename,
    MessageOut,
    PromptRequest,
    SuggestionsResponse,
)

_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    status.HTTP_404_NOT_FOUND: {"model": ErrorResponse, "description": "The user has no such chat"},
}
_LIMITED: dict[int | str, dict[str, Any]] = {
    status.HTTP_429_TOO_MANY_REQUESTS: {
        "model": ErrorResponse,
        "description": "A limit is reached; `Retry-After` says how many seconds to wait",
    },
    status.HTTP_503_SERVICE_UNAVAILABLE: {
        "model": ErrorResponse,
        "description": "The model, its provider's quota or the service's token budget is not available",
    },
}

router = APIRouter(
    prefix="/api/chats",
    tags=["chats"],
    responses={status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}},
)


@router.get("")
async def list_chats(
    user: CurrentUserDep,
    chats: ChatServiceDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=MAX_ID)] = 0,
) -> list[ChatOut]:
    """Return the user's chats, most recently active first."""
    return [ChatOut.model_validate(chat) for chat in await chats.page(user.id, limit, offset)]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_chat(user: CurrentUserDep, chats: ChatServiceDep) -> ChatOut:
    """Create an empty chat. It gets a title from its first message."""
    return ChatOut.model_validate(await chats.create(user.id))


@router.patch("/{chat_id}", responses=_NOT_FOUND)
async def rename_chat(
    chat_id: PathId, body: ChatRename, user: CurrentUserDep, chats: ChatServiceDep
) -> ChatOut:
    """Rename a chat."""
    return ChatOut.model_validate(await chats.rename(user.id, chat_id, body.title))


@router.delete("/{chat_id}", status_code=status.HTTP_204_NO_CONTENT, responses=_NOT_FOUND)
async def delete_chat(chat_id: PathId, user: CurrentUserDep, chats: ChatServiceDep) -> None:
    """Delete a chat with all its messages."""
    await chats.delete(user.id, chat_id)


@router.get("/{chat_id}/messages", responses=_NOT_FOUND)
async def list_messages(
    chat_id: PathId,
    user: CurrentUserDep,
    chats: ChatServiceDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    before: Annotated[int | None, Query(ge=1, le=MAX_ID)] = None,
) -> list[MessageOut]:
    """Return the newest messages of a chat, oldest first.

    For the page before it, pass the id of the first message received as ``before``.
    """
    return [MessageOut.model_validate(m) for m in await chats.messages(user.id, chat_id, limit, before)]


@router.post(
    "/{chat_id}/messages",
    responses=_NOT_FOUND
    | _LIMITED
    | {
        status.HTTP_400_BAD_REQUEST: {"model": ErrorResponse, "description": "There is no such model"},
        status.HTTP_502_BAD_GATEWAY: {"model": ErrorResponse, "description": "The answer was empty"},
    },
)
async def send_message(
    request: Request,
    chat_id: PathId,
    body: PromptRequest,
    user: CurrentUserDep,
    answers: AnswerServiceDep,
    memory: MemoryKeeperDep,
    background: BackgroundTasks,
) -> AnswerResponse:
    """Answer a question using the chat's recent messages and its summary.

    The question and the answer are saved to the chat. Closing the connection
    before the answer is ready stops the model, and nothing is saved.
    """
    answer = await answers.answer(
        user.id, chat_id, body.prompt, body.model, stopped=partial(wait_for_disconnect, request)
    )
    background.add_task(memory.update, user.id, chat_id, answer.model_id)
    return AnswerResponse(answer=answer.text, model=answer.model_id, chat=ChatOut.model_validate(answer.chat))


@router.get("/{chat_id}/suggestions", responses=_NOT_FOUND | _LIMITED)
async def suggestions(
    chat_id: PathId, user: CurrentUserDep, answers: AnswerServiceDep
) -> SuggestionsResponse:
    """Suggest quick replies to the chat's last answer.

    Separate from sending a message, so the answer is shown right away and the
    replies appear a moment later.
    """
    return SuggestionsResponse(suggestions=await answers.suggestions(user.id, chat_id))
