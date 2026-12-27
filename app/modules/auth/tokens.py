"""Access tokens: a signed JWT that names the user until it expires."""

from datetime import UTC, datetime, timedelta

import jwt

from app.core.exceptions import NotAuthenticatedError

_ALGORITHM = "HS256"


class TokenService:
    """Issues and checks access tokens signed with one secret."""

    def __init__(self, secret: str, lifetime: timedelta) -> None:
        """Store the signing key and how long a token stays valid."""
        self._secret = secret
        self._lifetime = lifetime

    def issue(self, user_id: int) -> str:
        """Create a token for the user."""
        payload = {"sub": str(user_id), "exp": datetime.now(UTC) + self._lifetime}
        return jwt.encode(payload, self._secret, algorithm=_ALGORITHM)

    def verify(self, token: str) -> int:
        """Return the id of the user the token names.

        Raises:
            NotAuthenticatedError: The token is invalid or expired.
        """
        try:
            payload = jwt.decode(
                token, self._secret, algorithms=[_ALGORITHM], options={"require": ["sub", "exp"]}
            )
            return int(payload["sub"])
        except (jwt.InvalidTokenError, ValueError) as error:
            raise NotAuthenticatedError("Not authenticated") from error
