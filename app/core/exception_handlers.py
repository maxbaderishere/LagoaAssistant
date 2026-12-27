"""Conversion of application errors into HTTP responses."""

import logging
from http import HTTPStatus

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.core.exceptions import (
    AppError,
    ModelError,
    NotAuthenticatedError,
    ServiceBudgetError,
    TooManyRequestsError,
)
from app.core.schemas import ErrorResponse, ValidationErrorResponse, ValidationIssue

logger = logging.getLogger(__name__)


async def _app_error(_: Request, error: Exception) -> JSONResponse:
    """Answer with the status, the code and the description of the error."""
    assert isinstance(error, AppError)  # noqa: S101  narrows the type, the handler is registered for it
    headers: dict[str, str] = {}
    if isinstance(error, TooManyRequestsError):
        headers["Retry-After"] = str(error.retry_after)
    if isinstance(error, NotAuthenticatedError):
        headers["WWW-Authenticate"] = "Bearer"
    if isinstance(error, ModelError | ServiceBudgetError):
        logger.warning("%s: %s", type(error).__name__, error.__cause__ or error.detail)
    body = ErrorResponse(detail=error.detail, code=error.code)
    return JSONResponse(body.model_dump(), status_code=error.status, headers=headers)


async def _validation_error(_: Request, error: Exception) -> JSONResponse:
    """Answer 422 with what is wrong, but without the values: one of them may be a password."""
    assert isinstance(error, RequestValidationError)  # noqa: S101
    body = ValidationErrorResponse(
        detail="Invalid request",
        code="invalid_request",
        errors=[ValidationIssue(loc=list(e["loc"]), msg=e["msg"]) for e in error.errors()],
    )
    return JSONResponse(body.model_dump(), status_code=status.HTTP_422_UNPROCESSABLE_CONTENT)


async def _http_error(_: Request, error: Exception) -> JSONResponse:
    """Answer the framework's own errors, such as an unknown path, in the shape of all the others."""
    assert isinstance(error, HTTPException)  # noqa: S101
    body = ErrorResponse(detail=error.detail, code=HTTPStatus(error.status_code).name.lower())
    return JSONResponse(body.model_dump(), status_code=error.status_code, headers=error.headers)


def register_exception_handlers(app: FastAPI) -> None:
    """Register the error handlers on the application."""
    app.add_exception_handler(AppError, _app_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(HTTPException, _http_error)
