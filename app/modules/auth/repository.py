"""Users in the database."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import UserModel


class UserRepository:
    """Reads and adds users. Never commits."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, login: str, password_hash: str) -> UserModel:
        """Add a user.

        Raises:
            IntegrityError: The login is taken.
        """
        user = UserModel(login=login, password_hash=password_hash)
        self._session.add(user)
        await self._session.flush()
        await self._session.refresh(user)
        return user

    async def get(self, user_id: int) -> UserModel | None:
        """Return the user with this id."""
        return await self._session.get(UserModel, user_id)

    async def by_login(self, login: str) -> UserModel | None:
        """Return the user with this login."""
        return await self._session.scalar(select(UserModel).where(UserModel.login == login))
