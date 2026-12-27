"""Types and response bodies shared by every module."""

from typing import Annotated

from fastapi import Path
from pydantic import AfterValidator, BaseModel

MAX_ID = 2**31 - 1
"""The largest id a PostgreSQL INTEGER holds; a bigger one makes the driver fail."""

PathId = Annotated[int, Path(ge=1, le=MAX_ID)]
"""An id of a row in a path."""


def _storable(value: str) -> str:
    if "\0" in value:
        raise ValueError("must not contain the NUL character")
    try:
        value.encode()
    except UnicodeEncodeError as error:
        # Half of a surrogate pair, which JSON can carry as "\\ud800"
        raise ValueError("must be valid Unicode") from error
    return value


StorableText = Annotated[str, AfterValidator(_storable)]
"""Text PostgreSQL can store."""


class ErrorResponse(BaseModel):
    """Body of every error.

    Attributes:
        detail: Description for people.
        code: Machine-readable reason (``app/core/exceptions.py``).
    """

    detail: str
    code: str


class ValidationIssue(BaseModel):
    """One wrong field of a request.

    Attributes:
        loc: Where it is, such as ``["body", "prompt"]``.
        msg: What is wrong with it.
    """

    loc: list[str | int]
    msg: str


class ValidationErrorResponse(ErrorResponse):
    """Body of a 422 answer to a malformed request."""

    errors: list[ValidationIssue]
