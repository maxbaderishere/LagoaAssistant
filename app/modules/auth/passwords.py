"""Password hashing with Argon2. Slow on purpose, so it runs outside the event loop."""

import asyncio

from pwdlib import PasswordHash

_hasher = PasswordHash.recommended()

_DUMMY_HASH = _hasher.hash("password used only to spend the time of a real check")
"""Checked when the login does not exist, so the answer takes as long as for a real user."""


async def hash_password(password: str) -> str:
    """Return a salted Argon2 hash of the password."""
    return await asyncio.to_thread(_hasher.hash, password)


async def verify_password(password: str, password_hash: str | None) -> bool:
    """Check a password against a stored hash.

    Args:
        password: The password the user typed.
        password_hash: The stored hash, or None when there is no such user.
    """
    matches = await asyncio.to_thread(_hasher.verify, password, password_hash or _DUMMY_HASH)
    return matches and password_hash is not None
