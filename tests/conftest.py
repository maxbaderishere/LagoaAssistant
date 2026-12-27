"""Token service shared by unit and integration tests."""

from datetime import timedelta

import pytest

from app.modules.auth.tokens import TokenService

SECRET = "test-secret-that-is-long-enough-for-hs256"


@pytest.fixture
def tokens() -> TokenService:
    return TokenService(SECRET, timedelta(minutes=5))
