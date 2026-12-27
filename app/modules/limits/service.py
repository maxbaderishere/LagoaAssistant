"""The rules: who may do what how often, and how many tokens they may spend."""

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import LimitSettings
from app.core.exceptions import (
    AnswerInProgressError,
    ServiceBudgetError,
    TokenBudgetError,
    TooManyAttemptsError,
    TooManyRequestsError,
)
from app.infrastructure.ai.client import AIClient, MeteredClient
from app.modules.limits.repository import Counter, LimitRepository

MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)

BUSY_RETRY_AFTER = 5
"""Seconds to wait while the previous question is being answered: when it ends is not known."""

_TOTAL_TOKENS_KEY = "tokens:day:total"


@dataclass(frozen=True, slots=True)
class Quota:
    """How much of a limit is used."""

    limit: int
    used: int
    resets_in: int


@dataclass(frozen=True, slots=True)
class Usage:
    """What a user has used of the day's limits."""

    messages: Quota
    tokens: Quota


class LimitService:
    """Counts what users do and refuses what is over a limit.

    Every method commits at once: what was counted stays counted even if the
    request fails later.
    """

    def __init__(self, session: AsyncSession, settings: LimitSettings) -> None:
        self._session = session
        self._settings = settings
        self._repository = LimitRepository(session)

    # ---------- models ----------

    @asynccontextmanager
    async def answer_slot(self, user_id: int, lifetime: timedelta) -> AsyncIterator[None]:
        """Hold the user's only answer slot for the duration of the block.

        Args:
            user_id: Who asks.
            lifetime: Longer than the block can take: afterwards the slot counts as abandoned.

        Raises:
            AnswerInProgressError: On entering, when another question is being answered.
        """
        token = uuid.uuid4().hex
        taken = await self._repository.take_slot(user_id, token, lifetime)
        await self._session.commit()
        if not taken:
            raise AnswerInProgressError("The previous question is still being answered", BUSY_RETRY_AFTER)
        try:
            yield
        except BaseException:
            # The block may have left a failed transaction behind
            await self._session.rollback()
            raise
        finally:
            await self._repository.free_slot(user_id, token)
            await self._session.commit()

    @asynccontextmanager
    async def metered(
        self, user_id: int, client: AIClient, max_answer_tokens: int, question_tokens: int = 0
    ) -> AsyncIterator[MeteredClient]:
        """Lend a client whose tokens are charged to the user and to the whole service.

        The estimate is taken from the budgets first and settled afterwards, so
        parallel requests cannot all spend the same last tokens. Local models
        are free: they need no budget.

        Args:
            user_id: Who pays.
            client: The model to ask.
            max_answer_tokens: Longest answer the model may write.
            question_tokens: Estimated tokens of the question, to reserve along with the answer.

        Raises:
            TokenBudgetError: On entering, when the user has spent the day's tokens.
            ServiceBudgetError: On entering, when all users together have.
        """
        metered = MeteredClient(client, max_answer_tokens)
        reserved = 0 if client.is_free else question_tokens + max_answer_tokens
        async with self.token_budget(user_id, reserved, lambda: metered.tokens):
            yield metered

    @asynccontextmanager
    async def token_budget(
        self, user_id: int, reserved: int, spent: Callable[[], int]
    ) -> AsyncIterator[None]:
        """Settle a reservation once, including when a stream is cancelled."""
        if reserved:
            await self._reserve(user_id, reserved)
        try:
            yield
        finally:
            await self._charge(user_id, spent() - reserved)

    async def _reserve(self, user_id: int, tokens: int) -> None:
        """Take tokens from both budgets, or from none if one of them was spent before."""
        own = await self._repository.add(self._tokens_key(user_id), tokens, DAY)
        total = await self._repository.add(_TOTAL_TOKENS_KEY, tokens, DAY)
        await self._session.commit()
        if own.used - tokens >= self._settings.tokens_per_day:
            await self._charge(user_id, -tokens)
            raise TokenBudgetError("The day's tokens are used up", own.resets_in)
        if total.used - tokens >= self._settings.total_tokens_per_day:
            await self._charge(user_id, -tokens)
            raise ServiceBudgetError("The service has used up its tokens for today", total.resets_in)

    async def _charge(self, user_id: int, tokens: int) -> None:
        """Take tokens from both budgets, or give them back if negative."""
        if tokens:
            await self._repository.add(self._tokens_key(user_id), tokens, DAY)
            await self._repository.add(_TOTAL_TOKENS_KEY, tokens, DAY)
            await self._session.commit()

    async def claim(self, task: str, lifetime: timedelta) -> bool:
        """Claim a background task, so nobody else does it at the same time; False if it is claimed.

        A claim that is not released, because the task failed or the server died, ends by itself.
        """
        claims = await self._repository.add(f"claim:{task}", 1, lifetime)
        await self._session.commit()
        return claims.used == 1

    async def release(self, task: str) -> None:
        """Let the task be claimed again."""
        await self._repository.reset(f"claim:{task}")
        await self._session.commit()

    async def count_message(self, user_id: int) -> None:
        """Count a question of the user.

        Raises:
            TooManyRequestsError: Too many questions in a minute or a day.
        """
        await self._count(
            f"messages:minute:{user_id}", self._settings.messages_per_minute, MINUTE, "Too many messages"
        )
        await self._count(
            f"messages:day:{user_id}", self._settings.messages_per_day, DAY, "The day's messages are used up"
        )

    async def count_suggestions(self, user_id: int) -> None:
        """Count a request for quick replies.

        Raises:
            TooManyRequestsError: Too many requests in a minute.
        """
        await self._count(
            f"suggestions:minute:{user_id}",
            self._settings.suggestions_per_minute,
            MINUTE,
            "Too many requests for quick replies",
        )

    async def usage(self, user_id: int) -> Usage:
        """Return what the user has used of the day's limits."""
        messages = await self._repository.get(f"messages:day:{user_id}")
        tokens = await self._repository.get(self._tokens_key(user_id))
        return Usage(
            messages=_quota(messages, self._settings.messages_per_day),
            tokens=_quota(tokens, self._settings.tokens_per_day),
        )

    @staticmethod
    def _tokens_key(user_id: int) -> str:
        return f"tokens:day:{user_id}"

    # ---------- sign-in ----------

    async def count_registration(self, address: str) -> None:
        """Count an attempt to sign up and the account it is about to make.

        Raises:
            TooManyRequestsError: Too many attempts or accounts from this address.
        """
        await self._count(
            f"registrations:{address}", self._settings.registrations_per_hour, HOUR, "Too many sign-ups"
        )
        await self._count(
            f"accounts:{address}", self._settings.accounts_per_day, DAY, "Too many accounts from this address"
        )

    async def forget_account(self, address: str) -> None:
        """Take back the account that was counted but not made."""
        await self._repository.add(f"accounts:{address}", -1, DAY)
        await self._session.commit()

    async def count_login(self, login: str, address: str) -> None:
        """Count a sign-in before the password is checked, so parallel guesses are counted too.

        The lock is on the login together with the address: otherwise anyone
        could lock another user out.

        Raises:
            TooManyAttemptsError: Too many sign-ins from this address.
        """
        window = timedelta(seconds=self._settings.login_window_seconds)
        message = "Too many sign-in attempts, try again later"
        await self._count(
            f"logins:{address}",
            self._settings.login_attempts_per_ip,
            window,
            message,
            error=TooManyAttemptsError,
        )
        await self._count(
            self._login_key(login, address),
            self._settings.login_attempts,
            window,
            message,
            error=TooManyAttemptsError,
        )

    async def forget_logins(self, login: str, address: str) -> None:
        """Forget the failed sign-ins to a login after a successful one."""
        await self._repository.reset(self._login_key(login, address))
        await self._session.commit()

    @staticmethod
    def _login_key(login: str, address: str) -> str:
        return f"logins:{address}:{login}"

    # ---------- shared ----------

    async def _count(
        self,
        key: str,
        limit: int,
        window: timedelta,
        message: str,
        error: type[TooManyRequestsError] = TooManyRequestsError,
    ) -> None:
        """Add one to a counter and refuse if that is over the limit."""
        counter = await self._repository.add(key, 1, window)
        await self._session.commit()
        if counter.used > limit:
            raise error(message, counter.resets_in)


def _quota(counter: Counter, limit: int) -> Quota:
    return Quota(limit=limit, used=min(counter.used, limit), resets_in=counter.resets_in)
