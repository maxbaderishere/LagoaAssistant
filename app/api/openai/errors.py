"""OpenAI-compatible error envelope and correlation IDs, including framework errors."""

from collections.abc import Callable, Coroutine
from typing import Any
from uuid import uuid4

from fastapi import Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.exceptions import TooManyRequestsError
from app.providers.compatible import ProviderError


def error_body(status: int, code: str, param: str | None = None) -> dict[str, Any]:
    kind = {401: "authentication_error", 403: "permission_error", 429: "rate_limit_error"}.get(
        status, "server_error" if status >= 500 else "invalid_request_error"
    )
    return {
        "error": {"message": code.replace("_", " ").capitalize(), "type": kind, "code": code, "param": param}
    }


class OpenAIRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def dispatch(request: Request) -> Response:
            try:
                return await handle(request)
            except RequestValidationError as error:
                issue = error.errors()[0]
                param = ".".join(map(str, issue["loc"][1:])) or None
                code = "unsupported_parameter" if issue["type"] == "extra_forbidden" else "invalid_request"
                return JSONResponse(error_body(400, code, param), 400)
            except (ProviderError, TooManyRequestsError) as error:
                headers = {"Retry-After": str(error.retry_after)} if error.retry_after else {}
                if error.status == 401:
                    headers["WWW-Authenticate"] = "Bearer"
                return JSONResponse(error_body(error.status, error.code), error.status, headers)

        return dispatch


class OpenAIMiddleware:
    """The body limiter may send a 413 directly, outside FastAPI exception handlers."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/v1/"):
            await self.app(scope, receive, send)
            return
        request_id = f"req_{uuid4().hex}"
        replaced = False

        async def respond(message: Message) -> None:
            nonlocal replaced
            if message["type"] == "http.response.start":
                status = message["status"]
                if status in (413, 405) or (status == 404 and scope.get("endpoint") is None):
                    replaced = True
                    code = {413: "request_too_large", 405: "method_not_allowed", 404: "not_found"}[status]
                    response = JSONResponse(error_body(status, code), status, {"X-Request-Id": request_id})
                    await response(scope, receive, send)
                    return
                MutableHeaders(scope=message)["X-Request-Id"] = request_id
            if not replaced:
                await send(message)

        await self.app(scope, receive, respond)
