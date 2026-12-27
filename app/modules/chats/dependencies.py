"""FastAPI dependencies of the chats."""

from typing import Annotated

from fastapi import Depends, Request

from app.core.dependencies import DbDep, SessionmakerDep
from app.gateway.dependencies import InferenceServiceDep
from app.modules.chats.memory import MemoryKeeper
from app.modules.chats.service import AnswerService, ChatService
from app.modules.limits.dependencies import LimitServiceDep
from app.modules.models.dependencies import ModelRegistryDep


def get_chat_service(session: DbDep) -> ChatService:
    """Return the chats for the request's session."""
    return ChatService(session)


def get_answer_service(
    request: Request,
    session: DbDep,
    inference: InferenceServiceDep,
    limits: LimitServiceDep,
    registry: ModelRegistryDep,
) -> AnswerService:
    """Return the service that answers in the chats."""
    return AnswerService(session, inference, limits, registry, request.app.state.ai_settings)


def get_memory_keeper(
    request: Request, sessions: SessionmakerDep, registry: ModelRegistryDep
) -> MemoryKeeper:
    """Return the keeper of the summaries; it outlives the request's session."""
    return MemoryKeeper(sessions, registry, request.app.state.ai_settings, request.app.state.limit_settings)


ChatServiceDep = Annotated[ChatService, Depends(get_chat_service)]
AnswerServiceDep = Annotated[AnswerService, Depends(get_answer_service)]
MemoryKeeperDep = Annotated[MemoryKeeper, Depends(get_memory_keeper)]
