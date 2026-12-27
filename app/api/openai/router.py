"""Project-authorized Chat Completions. The caller owns the entire conversation."""

import asyncio
import json
import time
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AsyncExitStack, aclosing
from datetime import timedelta
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.api.openai.catalog import Route
from app.api.openai.errors import OpenAIRoute, error_body
from app.api.openai.schemas import ChatCompletionRequest
from app.core.cancellation import run_until_stopped, wait_for_disconnect
from app.core.config import AISettings
from app.core.dependencies import DbDep, get_sessionmaker
from app.modules.limits.service import LimitService
from app.modules.projects.service import Principal, authenticate
from app.providers.compatible import ProviderError

router = APIRouter(prefix="/v1", tags=["OpenAI"], route_class=OpenAIRoute)
_bearer = HTTPBearer(auto_error=False, scheme_name="ProjectKey")


async def authorize(
    request: Request,
    session: DbDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    if not request.app.state.ai_settings.v1_model:
        raise ProviderError(404, "not_found")
    principal = await authenticate(session, credentials.credentials) if credentials else None
    if principal is None:
        raise ProviderError(401, "invalid_api_key")
    return principal


Key = Annotated[Principal, Depends(authorize)]


@router.get("/models")
async def models(request: Request, key: Key) -> dict[str, Any]:
    if "models" not in key.operations:
        raise ProviderError(403, "permission_denied")
    data = []
    if request.app.state.coding and "coding" in key.models:
        data.append({"id": "coding", "object": "model", "created": 0, "owned_by": "lagoa"})
    return {"object": "list", "data": data}


async def resources() -> AsyncIterator[AsyncExitStack]:
    # Request scope outlives a StreamingResponse, even if the client disconnects.
    async with AsyncExitStack() as stack:
        yield stack


def event(body: dict[str, Any]) -> str:
    return "data: " + json.dumps(body, separators=(",", ":")) + "\n\n"


class Completion:
    def __init__(self, body: ChatCompletionRequest, route: Route, settings: AISettings) -> None:
        self.route = route
        self.metadata = {"id": f"chatcmpl_{uuid4().hex}", "model": body.model, "created": int(time.time())}
        self.payload = body.model_dump(exclude_none=True)
        limit = body.max_completion_tokens or settings.max_answer_tokens
        if limit > settings.max_answer_tokens:
            raise ProviderError(400, "max_completion_tokens_exceeded")
        self.payload["max_completion_tokens"] = limit
        self.include_usage = bool(body.stream_options and body.stream_options.include_usage)
        if body.stream:
            self.payload["stream_options"] = {"include_usage": True}
        self.prompt = (len(body.model_dump_json()) + 2) // 3
        self.reserve = 0 if route.local else self.prompt + limit
        self.usage: dict[str, int] | None = None
        self.estimate = 0
        self.timeout = settings.answer_timeout

    def spent(self) -> int:
        if self.route.local:
            return 0
        return self.usage["total_tokens"] if self.usage else self.estimate

    async def start(self, stack: AsyncExitStack) -> Response:
        self.deadline = asyncio.get_running_loop().time() + self.timeout
        try:
            async with asyncio.timeout_at(self.deadline):
                if not self.payload["stream"]:
                    result = await self.route.provider.generate(self.payload)
                    self.usage = result["usage"]
                    self.estimate = self.prompt + len(json.dumps(result["choices"])) // 3
                    return JSONResponse({**self.metadata, "object": "chat.completion", **result})
                chunks = await stack.enter_async_context(aclosing(self.route.provider.stream(self.payload)))
                # Fail with an HTTP error while we can still choose the response status.
                first = await anext(chunks)
        except TimeoutError:
            raise ProviderError(504, "provider_timeout") from None
        except asyncio.CancelledError:
            self.estimate = self.prompt
            raise
        return StreamingResponse(
            self.events(first, chunks),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def events(
        self, chunk: dict[str, Any], chunks: AsyncGenerator[dict[str, Any]]
    ) -> AsyncIterator[str]:
        meta = {**self.metadata, "object": "chat.completion.chunk"}
        self.estimate = self.prompt
        try:
            while True:
                if chunk.get("usage"):
                    self.usage = chunk["usage"]
                if choices := chunk["choices"]:
                    self.estimate += len(json.dumps(choices[0]["delta"], ensure_ascii=False)) // 3
                    yield event({**meta, "choices": choices, "usage": None})
                async with asyncio.timeout_at(self.deadline):
                    following = await anext(chunks, None)
                if following is None:
                    break
                chunk = following
        except TimeoutError:
            yield event(error_body(504, "provider_timeout"))
            return
        except ProviderError as error:
            yield event(error_body(error.status, error.code))
            return
        if self.include_usage and self.usage:
            yield event({**meta, "choices": [], "usage": self.usage})
        yield "data: [DONE]\n\n"


@router.post("/chat/completions")
async def complete(
    request: Request,
    body: ChatCompletionRequest,
    key: Key,
    stack: Annotated[AsyncExitStack, Depends(resources)],
) -> Response:
    if "chat.completions" not in key.operations:
        raise ProviderError(403, "permission_denied")
    if body.model != "coding":
        raise ProviderError(404, "model_not_found")
    if body.model not in key.models:
        raise ProviderError(403, "permission_denied")
    route: Route | None = request.app.state.coding
    if route is None:
        raise ProviderError(503, "model_unavailable")
    completion = Completion(body, route, request.app.state.ai_settings)
    session = await stack.enter_async_context(get_sessionmaker(request)())
    limits = LimitService(session, request.app.state.limit_settings)
    lifetime = timedelta(seconds=completion.timeout + 60)
    await stack.enter_async_context(limits.answer_slot(key.user_id, lifetime))
    await stack.enter_async_context(limits.token_budget(key.user_id, completion.reserve, completion.spent))
    await limits.count_message(key.user_id)
    return await run_until_stopped(completion.start(stack), lambda: wait_for_disconnect(request))
