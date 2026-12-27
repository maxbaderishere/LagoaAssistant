"""Access tokens: which are accepted and which are not."""

from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.core.exceptions import NotAuthenticatedError
from app.modules.auth.tokens import TokenService
from tests.conftest import SECRET

LATER = datetime.now(UTC) + timedelta(hours=1)


def sign(payload: dict[str, object], key: str = SECRET, algorithm: str = "HS256") -> str:
    return jwt.encode(payload, key, algorithm=algorithm)


def test_token_names_its_user(tokens: TokenService) -> None:
    assert tokens.verify(tokens.issue(42)) == 42


def test_token_lives_as_long_as_told() -> None:
    before = datetime.now(UTC)

    token = TokenService(SECRET, timedelta(hours=2)).issue(1)

    expires = datetime.fromtimestamp(jwt.decode(token, SECRET, algorithms=["HS256"])["exp"], UTC)
    assert timedelta(seconds=-1) <= expires - before - timedelta(hours=2) <= timedelta(seconds=5)


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(TokenService(SECRET, timedelta(seconds=-1)).issue(1), id="expired"),
        pytest.param(
            sign({"sub": "1", "exp": LATER}, key="another-secret-of-the-same-length-ok"), id="other-key"
        ),
        pytest.param(sign({"sub": "1", "exp": LATER}, key="", algorithm="none"), id="unsigned"),
        pytest.param(sign({"sub": "1"}), id="without-exp"),
        pytest.param(sign({"exp": LATER}), id="without-sub"),
        pytest.param(sign({"sub": "max", "exp": LATER}), id="non-numeric-sub"),
        pytest.param(sign({"sub": "", "exp": LATER}), id="empty-sub"),
        pytest.param("", id="empty"),
        pytest.param("garbage", id="not-a-jwt"),
        pytest.param("é.é.é", id="not-ascii"),
    ],
)
def test_bad_token_is_refused(tokens: TokenService, token: str) -> None:
    with pytest.raises(NotAuthenticatedError):
        tokens.verify(token)


def test_token_of_another_algorithm_is_refused() -> None:
    secret = SECRET * 2

    with pytest.raises(NotAuthenticatedError):
        TokenService(secret, timedelta(minutes=5)).verify(
            sign({"sub": "1", "exp": LATER}, key=secret, algorithm="HS512")
        )


def test_changed_token_is_refused(tokens: TokenService) -> None:
    header, _, signature = tokens.issue(1).split(".")
    payload = tokens.issue(2).split(".")[1]

    with pytest.raises(NotAuthenticatedError):
        tokens.verify(f"{header}.{payload}.{signature}")
