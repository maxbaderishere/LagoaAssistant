"""Application errors. Each knows its HTTP status and its machine-readable code."""

from http import HTTPStatus
from typing import ClassVar


class AppError(Exception):
    """Base class of the errors a client may see.

    Attributes:
        status: HTTP status of the response.
        code: Machine-readable reason, sent as ``code``.
        detail: Description for people, sent as ``detail``.
    """

    status: ClassVar[int] = HTTPStatus.INTERNAL_SERVER_ERROR
    code: ClassVar[str] = "internal_error"

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class NotAuthenticatedError(AppError):
    """The request has no valid access token, or its user is gone."""

    status = HTTPStatus.UNAUTHORIZED
    code = "not_authenticated"


class InvalidCredentialsError(AppError):
    """The login or the password is wrong; which one is not told."""

    status = HTTPStatus.UNAUTHORIZED
    code = "invalid_credentials"


class LoginTakenError(AppError):
    """Somebody else has this login."""

    status = HTTPStatus.CONFLICT
    code = "login_taken"


class ChatNotFoundError(AppError):
    """No such chat, or it belongs to someone else: ids of other users' chats are not revealed."""

    status = HTTPStatus.NOT_FOUND
    code = "chat_not_found"


class ClientClosedRequestError(AppError):
    """The user stopped the request. Nobody receives this answer, it only shows in the access log."""

    status = 499  # not in the standard: a convention that comes from nginx
    code = "client_closed_request"


# ---------- limits ----------


class TooManyRequestsError(AppError):
    """The client must wait before trying again.

    Attributes:
        retry_after: Whole seconds to wait, sent as ``Retry-After``.
    """

    status = HTTPStatus.TOO_MANY_REQUESTS
    code = "too_many_requests"

    def __init__(self, detail: str, retry_after: int) -> None:
        super().__init__(detail)
        self.retry_after = retry_after


class TooManyAttemptsError(TooManyRequestsError):
    """Too many sign-ins from this address."""

    code = "too_many_attempts"


class TokenBudgetError(TooManyRequestsError):
    """The user has spent the day's tokens."""

    code = "token_budget_exceeded"


class ServiceBudgetError(TooManyRequestsError):
    """All users together have spent the day's tokens."""

    status = HTTPStatus.SERVICE_UNAVAILABLE
    code = "service_budget_exceeded"


class AnswerInProgressError(TooManyRequestsError):
    """The user's previous question is still being answered."""

    code = "answer_in_progress"


# ---------- models ----------


class UnknownModelError(AppError):
    """The requested model is not among the available ones."""

    status = HTTPStatus.BAD_REQUEST
    code = "unknown_model"


class NoModelsError(AppError):
    """No model is available: no API key is set and Ollama does not run."""

    status = HTTPStatus.SERVICE_UNAVAILABLE
    code = "no_models"


class ModelError(AppError):
    """A model did not give a usable answer.

    Attributes:
        tokens: Tokens the provider charges for all the same.
    """

    status = HTTPStatus.BAD_GATEWAY
    code = "model_error"

    def __init__(self, detail: str, tokens: int = 0) -> None:
        super().__init__(detail)
        self.tokens = tokens


class ModelUnavailableError(ModelError):
    """The provider cannot be reached, failed or did not answer in time."""

    status = HTTPStatus.SERVICE_UNAVAILABLE
    code = "model_unavailable"


class ModelQuotaError(ModelError):
    """The provider refuses more requests for now: its own quota is used up."""

    status = HTTPStatus.SERVICE_UNAVAILABLE
    code = "model_quota_exceeded"


class ModelRefusedError(ModelError):
    """The model declined to answer for safety reasons."""

    status = HTTPStatus.UNPROCESSABLE_CONTENT
    code = "model_refused"


class EmptyAnswerError(ModelError):
    """The model returned no text, for example because its reasoning used up the token limit."""

    code = "empty_answer"
