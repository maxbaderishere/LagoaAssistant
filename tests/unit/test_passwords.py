"""Password hashing: what is stored, what matches, and what a missing user costs."""

import threading

import pytest

from app.modules.auth import passwords
from app.modules.auth.passwords import hash_password, verify_password

PASSWORD = "correct horse battery"


class RecordingHasher:
    """Remembers the hashes it was asked to check and the threads it worked in."""

    def __init__(self) -> None:
        self.checked: list[str] = []
        self.threads: set[int] = set()

    def hash(self, password: str) -> str:
        self.threads.add(threading.get_ident())
        return f"hash of {password}"

    def verify(self, password: str, password_hash: str) -> bool:
        self.threads.add(threading.get_ident())
        self.checked.append(password_hash)
        return True


@pytest.fixture
def hasher(monkeypatch: pytest.MonkeyPatch) -> RecordingHasher:
    hasher = RecordingHasher()
    monkeypatch.setattr(passwords, "_hasher", hasher)
    return hasher


async def test_hash_is_salted_argon2_without_the_password() -> None:
    first, second = await hash_password(PASSWORD), await hash_password(PASSWORD)

    assert first.startswith("$argon2id$")
    assert first != second
    assert PASSWORD not in first


async def test_only_the_same_password_matches() -> None:
    stored = await hash_password(PASSWORD)

    assert await verify_password(PASSWORD, stored) is True
    assert await verify_password(PASSWORD.upper(), stored) is False


async def test_nothing_matches_a_missing_user() -> None:
    dummy = "password used only to spend the time of a real check"

    assert await verify_password(dummy, None) is False


async def test_missing_user_costs_a_real_check(hasher: RecordingHasher) -> None:
    assert await verify_password(PASSWORD, None) is False

    assert len(hasher.checked) == 1
    assert hasher.checked[0].startswith("$argon2id$")


async def test_hashing_does_not_block_the_event_loop(hasher: RecordingHasher) -> None:
    await verify_password(PASSWORD, await hash_password(PASSWORD))

    assert hasher.threads
    assert threading.get_ident() not in hasher.threads
