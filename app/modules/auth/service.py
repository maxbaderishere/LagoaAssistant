"""Registration and sign-in."""

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import InvalidCredentialsError, LoginTakenError, NotAuthenticatedError
from app.modules.auth.models import UserModel
from app.modules.auth.passwords import hash_password, verify_password
from app.modules.auth.repository import UserRepository
from app.modules.limits.service import LimitService


class AuthService:
    """Creates accounts and checks passwords, within the limits of the caller's address."""

    def __init__(self, session: AsyncSession, limits: LimitService) -> None:
        self._session = session
        self._users = UserRepository(session)
        self._limits = limits

    async def register(self, login: str, password: str, address: str) -> UserModel:
        """Create an account.

        Args:
            login: Normalized login.
            password: The password to hash.
            address: Network address of the caller.

        Raises:
            TooManyRequestsError: Too many sign-ups from this address.
            LoginTakenError: Somebody has this login.
        """
        await self._limits.count_registration(address)
        password_hash = await hash_password(password)
        try:
            user = await self._users.add(login, password_hash)
        except IntegrityError as error:
            await self._session.rollback()
            await self._limits.forget_account(address)
            raise LoginTakenError("Login is already taken") from error
        await self._session.commit()
        return user

    async def login(self, login: str, password: str, address: str) -> UserModel:
        """Check the login and the password.

        Raises:
            TooManyAttemptsError: Too many sign-ins from this address.
            InvalidCredentialsError: The login or the password is wrong.
        """
        await self._limits.count_login(login, address)
        user = await self._users.by_login(login)
        # The connection goes back to the pool while the password is checked
        await self._session.commit()
        # Checked for an unknown login too: the time of the answer must not tell which logins exist
        if not await verify_password(password, user.password_hash if user else None) or user is None:
            raise InvalidCredentialsError("Invalid login or password")
        await self._limits.forget_logins(login, address)
        return user

    async def user(self, user_id: int) -> UserModel:
        """Return the user a token names.

        Raises:
            NotAuthenticatedError: The user no longer exists.
        """
        user = await self._users.get(user_id)
        if user is None:
            raise NotAuthenticatedError("Not authenticated")
        return user
