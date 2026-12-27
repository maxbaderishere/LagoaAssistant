"""The rules of the limits, and the counters and answer slots they are kept in."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta

import pytest
from sqlalchemy import func, text, update
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import LimitSettings
from app.core.exceptions import (
    AnswerInProgressError,
    ServiceBudgetError,
    TokenBudgetError,
    TooManyAttemptsError,
    TooManyRequestsError,
)
from app.gateway.types import InferenceRequest, UserMessage
from app.modules.auth.models import UserModel
from app.modules.limits.models import AnswerSlotModel, CounterModel
from app.modules.limits.repository import Counter, LimitRepository
from app.modules.limits.service import LimitService
from tests.fakes import FakeAI
from tests.integration.conftest import MakeUser

type Sessions = async_sessionmaker[AsyncSession]
type Action = Callable[[LimitService], Awaitable[None]]

MINUTE = timedelta(minutes=1)
HOME = "203.0.113.7"
OFFICE = "203.0.113.8"


@pytest.fixture
def repository(session: AsyncSession) -> LimitRepository:
    return LimitRepository(session)


async def move_ends(session: AsyncSession, ends_in: timedelta) -> None:
    """Move the end of every counter's window to this much from now."""
    await session.execute(update(CounterModel).values(resets_at=func.now() + ends_in))
    await session.commit()


async def in_parallel(sessions: Sessions, settings: LimitSettings, action: Action, times: int) -> int:
    """Do the action in sessions of their own at once; return how many got through."""

    async def once() -> bool:
        async with sessions() as session:
            try:
                await action(LimitService(session, settings))
            except TooManyRequestsError:
                return False
            return True

    return sum(await asyncio.gather(*(once() for _ in range(times))))


async def refused(action: Awaitable[None]) -> TooManyRequestsError:
    with pytest.raises(TooManyRequestsError) as caught:
        await action
    return caught.value


# ---------- counters ----------


async def test_counter_adds_up_within_its_window(repository: LimitRepository) -> None:
    assert await repository.add("key", 3, MINUTE) == Counter(used=3, resets_in=60)
    assert (await repository.add("key", 2, MINUTE)).used == 5
    assert (await repository.get("key")).used == 5


async def test_later_use_does_not_extend_the_window(
    repository: LimitRepository, session: AsyncSession
) -> None:
    await repository.add("key", 1, MINUTE)
    await move_ends(session, timedelta(seconds=10))

    assert (await repository.add("key", 1, MINUTE)).resets_in <= 10


async def test_ended_counter_starts_over(repository: LimitRepository, session: AsyncSession) -> None:
    await repository.add("key", 5, MINUTE)
    await move_ends(session, timedelta(seconds=-1))

    assert await repository.get("key") == Counter(used=0, resets_in=0)
    assert await repository.add("key", 1, MINUTE) == Counter(used=1, resets_in=60)
    assert (await repository.add("key", 1, MINUTE)).used == 2


async def test_rest_of_a_second_is_a_whole_one(repository: LimitRepository) -> None:
    assert (await repository.add("key", 1, timedelta(seconds=1.2))).resets_in == 2


async def test_unused_counter_is_zero(repository: LimitRepository) -> None:
    assert await repository.get("never used") == Counter(used=0, resets_in=0)


async def test_reset_forgets_one_counter(repository: LimitRepository) -> None:
    await repository.add("key", 1, MINUTE)
    await repository.add("other", 1, MINUTE)

    await repository.reset("key")

    assert (await repository.get("key")).used == 0
    assert (await repository.get("other")).used == 1


@pytest.mark.parametrize("ended", [False, True], ids=["new", "ended"])
async def test_parallel_increments_are_all_counted(sessions: Sessions, ended: bool) -> None:
    async def add(amount: int) -> None:
        async with sessions.begin() as session:
            await LimitRepository(session).add("key", amount, MINUTE)

    if ended:
        await add(100)
        async with sessions() as session:
            await move_ends(session, timedelta(seconds=-1))

    await asyncio.gather(*(add(2) for _ in range(6)))

    async with sessions() as session:
        assert (await LimitRepository(session).get("key")).used == 12


# ---------- messages and quick replies ----------


async def test_messages_per_minute(
    limits: LimitService, limit_settings: LimitSettings, session: AsyncSession
) -> None:
    limit_settings.messages_per_minute = 2
    await limits.count_message(1)
    await limits.count_message(1)

    error = await refused(limits.count_message(1))
    assert type(error) is TooManyRequestsError
    assert 0 < error.retry_after <= 60
    await limits.count_message(2)

    await move_ends(session, timedelta(seconds=-1))
    await limits.count_message(1)


async def test_messages_per_day(limits: LimitService, limit_settings: LimitSettings) -> None:
    limit_settings.messages_per_day = 1
    await limits.count_message(1)

    error = await refused(limits.count_message(1))
    assert type(error) is TooManyRequestsError
    assert 23 * 3600 < error.retry_after <= 24 * 3600
    await limits.count_message(2)


async def test_message_refused_by_the_minute_does_not_use_up_the_day(
    limits: LimitService, limit_settings: LimitSettings
) -> None:
    limit_settings.messages_per_minute = 1
    await limits.count_message(1)

    await refused(limits.count_message(1))

    assert (await limits.usage(1)).messages.used == 1


async def test_suggestions_per_minute(
    limits: LimitService, limit_settings: LimitSettings, session: AsyncSession
) -> None:
    limit_settings.suggestions_per_minute = 1
    await limits.count_suggestions(1)

    assert 0 < (await refused(limits.count_suggestions(1))).retry_after <= 60
    await limits.count_suggestions(2)
    await limits.count_message(1)

    await move_ends(session, timedelta(seconds=-1))
    await limits.count_suggestions(1)


@pytest.mark.parametrize("field", ["messages_per_minute", "messages_per_day"])
async def test_exactly_the_limit_of_parallel_messages_gets_through(
    sessions: Sessions, limit_settings: LimitSettings, field: str
) -> None:
    setattr(limit_settings, field, 3)

    assert await in_parallel(sessions, limit_settings, lambda limits: limits.count_message(1), 6) == 3


# ---------- tokens ----------


async def spend(limits: LimitService, user_id: int, tokens: int, estimate: int = 1) -> None:
    async with limits.metered(user_id, FakeAI(tokens=tokens), estimate) as ai:
        await ai.generate(InferenceRequest((UserMessage("?"),)))


async def test_user_budget_ends_when_it_is_spent(
    limits: LimitService, limit_settings: LimitSettings, session: AsyncSession
) -> None:
    limit_settings.tokens_per_day = 100
    await spend(limits, 1, 99)
    await spend(limits, 1, 1)

    error = await refused(spend(limits, 1, 1))
    assert isinstance(error, TokenBudgetError)
    assert 23 * 3600 < error.retry_after <= 24 * 3600
    await spend(limits, 2, 1)

    await move_ends(session, timedelta(seconds=-1))
    await spend(limits, 1, 1)


async def test_service_budget_is_shared_by_all_users(
    limits: LimitService, limit_settings: LimitSettings
) -> None:
    limit_settings.total_tokens_per_day = 100
    await spend(limits, 1, 60)
    await spend(limits, 2, 40)

    error = await refused(spend(limits, 3, 1))
    assert isinstance(error, ServiceBudgetError)
    assert 23 * 3600 < error.retry_after <= 24 * 3600
    assert (await limits.usage(3)).tokens.used == 0


async def test_parallel_answers_cannot_spend_the_same_last_tokens(
    sessions: Sessions, limit_settings: LimitSettings, limits: LimitService
) -> None:
    limit_settings.total_tokens_per_day = 100
    users = iter(range(1, 9))

    # An answer costs as much as was reserved for it: 60 are left for the second one, none for the third
    assert await in_parallel(sessions, limit_settings, lambda own: spend(own, next(users), 60, 60), 8) == 2


async def test_only_the_tokens_really_used_are_charged(limits: LimitService) -> None:
    await spend(limits, 1, 30, estimate=5000)

    assert (await limits.usage(1)).tokens.used == 30


async def test_block_that_fails_gives_the_reserved_tokens_back(limits: LimitService) -> None:
    with pytest.raises(LookupError):
        async with limits.metered(1, FakeAI(), 5000):
            raise LookupError

    assert (await limits.usage(1)).tokens.used == 0


async def test_tokens_given_back_after_the_window_ended_do_not_enlarge_the_next_budget(
    limits: LimitService, session: AsyncSession
) -> None:
    async with limits.metered(1, FakeAI(), 5000):
        await move_ends(session, timedelta(seconds=-1))
    await spend(limits, 1, 30)

    assert (await limits.usage(1)).tokens.used == 30


async def test_local_model_needs_no_budget(
    limits: LimitService, limit_settings: LimitSettings, session: AsyncSession
) -> None:
    limit_settings.tokens_per_day = 1
    await spend(limits, 1, 1)
    local = FakeAI(tokens=7)
    local.is_free = True

    async with limits.metered(1, local, 5000) as ai:
        await ai.generate(InferenceRequest((UserMessage("?"),)))

    assert (await limits.usage(1)).tokens.used == 1


# ---------- background tasks ----------


async def test_task_is_claimed_once_until_it_is_released(limits: LimitService) -> None:
    assert await limits.claim("task", MINUTE)
    assert not await limits.claim("task", MINUTE)
    assert await limits.claim("another", MINUTE)

    await limits.release("task")

    assert await limits.claim("task", MINUTE)


async def test_claim_of_a_task_that_never_ended_expires(limits: LimitService, session: AsyncSession) -> None:
    await limits.claim("task", MINUTE)
    await move_ends(session, timedelta(seconds=-1))

    assert await limits.claim("task", MINUTE)


# ---------- usage ----------


async def test_usage_shows_no_more_than_the_limit(
    limits: LimitService, limit_settings: LimitSettings
) -> None:
    limit_settings.tokens_per_day = 100
    limit_settings.messages_per_day = 5
    await limits.count_message(1)
    await spend(limits, 1, 250)

    usage = await limits.usage(1)

    assert (usage.messages.limit, usage.messages.used) == (5, 1)
    assert (usage.tokens.limit, usage.tokens.used) == (100, 100)
    assert 23 * 3600 < usage.messages.resets_in <= 24 * 3600
    assert 23 * 3600 < usage.tokens.resets_in <= 24 * 3600


# ---------- sign-in ----------


async def test_registrations_per_address(
    limits: LimitService, limit_settings: LimitSettings, session: AsyncSession
) -> None:
    limit_settings.registrations_per_hour = 1
    await limits.count_registration(HOME)

    error = await refused(limits.count_registration(HOME))
    assert type(error) is TooManyRequestsError
    assert 60 < error.retry_after <= 3600
    await limits.count_registration(OFFICE)

    await move_ends(session, timedelta(seconds=-1))
    await limits.count_registration(HOME)


async def test_attempts_at_one_login(
    limits: LimitService, limit_settings: LimitSettings, session: AsyncSession
) -> None:
    limit_settings.login_attempts = 2
    limit_settings.login_window_seconds = 30
    await limits.count_login("max", HOME)
    await limits.count_login("max", HOME)

    error = await refused(limits.count_login("max", HOME))
    assert isinstance(error, TooManyAttemptsError)
    assert 0 < error.retry_after <= 30
    await limits.count_login("ann", HOME)
    await limits.count_login("max", OFFICE)

    await move_ends(session, timedelta(seconds=-1))
    await limits.count_login("max", HOME)


async def test_attempts_of_one_address_at_many_logins(
    limits: LimitService, limit_settings: LimitSettings
) -> None:
    limit_settings.login_attempts_per_ip = 2
    await limits.count_login("ann", HOME)
    await limits.count_login("bob", HOME)

    assert isinstance(await refused(limits.count_login("max", HOME)), TooManyAttemptsError)
    await limits.count_login("max", OFFICE)


async def test_success_forgets_the_attempts_at_that_login_only(
    limits: LimitService, limit_settings: LimitSettings
) -> None:
    limit_settings.login_attempts = 1
    await limits.count_login("max", HOME)
    await limits.count_login("ann", HOME)

    await limits.forget_logins("max", HOME)

    await limits.count_login("max", HOME)
    await refused(limits.count_login("ann", HOME))


async def test_success_does_not_forget_the_attempts_of_the_address(
    limits: LimitService, limit_settings: LimitSettings
) -> None:
    limit_settings.login_attempts_per_ip = 1
    await limits.count_login("max", HOME)

    await limits.forget_logins("max", HOME)

    await refused(limits.count_login("max", HOME))


@pytest.mark.parametrize("field", ["login_attempts", "login_attempts_per_ip"])
async def test_exactly_the_limit_of_parallel_sign_ins_gets_through(
    sessions: Sessions, limit_settings: LimitSettings, field: str
) -> None:
    setattr(limit_settings, field, 3)

    passed = await in_parallel(sessions, limit_settings, lambda limits: limits.count_login("max", HOME), 6)

    assert passed == 3


async def test_exactly_the_limit_of_parallel_sign_ups_gets_through(
    sessions: Sessions, limit_settings: LimitSettings
) -> None:
    limit_settings.registrations_per_hour = 3

    assert await in_parallel(sessions, limit_settings, lambda limits: limits.count_registration(HOME), 6) == 3


# ---------- the answer slot ----------


async def assert_slot_is_free(limits: LimitService, user: UserModel) -> None:
    async with limits.answer_slot(user.id, MINUTE):
        pass


async def test_slot_is_held_for_the_block(
    limits: LimitService, sessions: Sessions, limit_settings: LimitSettings, user: UserModel
) -> None:
    async with limits.answer_slot(user.id, MINUTE), sessions() as session:
        other = LimitService(session, limit_settings)
        with pytest.raises(AnswerInProgressError) as caught:
            await assert_slot_is_free(other, user)
        # The refusal has not freed the slot of the first question
        with pytest.raises(AnswerInProgressError):
            await assert_slot_is_free(other, user)

    assert caught.value.retry_after == 5
    await assert_slot_is_free(limits, user)


async def test_users_do_not_share_a_slot(limits: LimitService, user: UserModel, make_user: MakeUser) -> None:
    other = await make_user("ann")

    async with limits.answer_slot(user.id, MINUTE):
        await assert_slot_is_free(limits, other)


async def test_exactly_one_of_parallel_questions_takes_the_slot(
    sessions: Sessions, limit_settings: LimitSettings, user: UserModel
) -> None:
    refusals = 0
    others_refused = asyncio.Event()

    async def ask() -> bool:
        nonlocal refusals
        async with sessions() as session:
            try:
                async with LimitService(session, limit_settings).answer_slot(user.id, MINUTE):
                    await others_refused.wait()
            except AnswerInProgressError:
                refusals += 1
                if refusals == 4:
                    others_refused.set()
                return False
            return True

    async with asyncio.timeout(10):
        answered = await asyncio.gather(*(ask() for _ in range(5)))

    assert sum(answered) == 1


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_slot_is_free_after_a_failure(
    limits: LimitService, user: UserModel, error: type[BaseException]
) -> None:
    with pytest.raises(error):
        async with limits.answer_slot(user.id, MINUTE):
            raise error

    await assert_slot_is_free(limits, user)


async def test_slot_is_free_after_a_failed_transaction(
    limits: LimitService, session: AsyncSession, make_user: MakeUser
) -> None:
    user_id = (await make_user("ann")).id

    with pytest.raises(ProgrammingError):
        async with limits.answer_slot(user_id, MINUTE):
            await session.execute(text("SELECT * FROM no_such_table"))

    async with limits.answer_slot(user_id, MINUTE):
        pass


async def test_abandoned_slot_expires(limits: LimitService, session: AsyncSession, user: UserModel) -> None:
    session.add(AnswerSlotModel(user_id=user.id, token="crashed", expires_at=func.now() - MINUTE))
    await session.commit()

    await assert_slot_is_free(limits, user)


async def test_late_question_does_not_free_the_slot_of_the_next_one(
    sessions: Sessions, limit_settings: LimitSettings, user: UserModel
) -> None:
    async with sessions() as first, sessions() as second, sessions() as third:
        late = LimitService(first, limit_settings).answer_slot(user.id, MINUTE)
        await late.__aenter__()
        await third.execute(update(AnswerSlotModel).values(expires_at=func.now()))
        await third.commit()

        async with LimitService(second, limit_settings).answer_slot(user.id, MINUTE):
            await late.__aexit__(None, None, None)

            with pytest.raises(AnswerInProgressError):
                await assert_slot_is_free(LimitService(third, limit_settings), user)


async def test_accounts_per_address_in_a_day(
    limits: LimitService, limit_settings: LimitSettings, session: AsyncSession
) -> None:
    limit_settings.accounts_per_day = 1
    await limits.count_registration(HOME)

    error = await refused(limits.count_registration(HOME))

    assert 23 * 3600 < error.retry_after <= 24 * 3600
    await limits.count_registration(OFFICE)


async def test_account_that_was_not_made_is_forgotten(
    limits: LimitService, limit_settings: LimitSettings
) -> None:
    limit_settings.accounts_per_day = 1
    await limits.count_registration(HOME)
    await limits.forget_account(HOME)

    await limits.count_registration(HOME)
