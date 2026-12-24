"""A registration waits for the membership lock without blocking the event
loop. A request that holds the lock ends its transaction in its dependency
teardown, which the event loop runs. If the registration blocks the loop, the
two wait for each other until the lock timeout, and the registration fails.

The wait lets other sign-ups run, so the write checks its preconditions again."""

import asyncio
import threading
import time
from collections.abc import Generator
from contextlib import AbstractAsyncContextManager
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi.concurrency import contextmanager_in_threadpool
from fastapi_users.exceptions import UserAlreadyExists
from fastapi_users.password import PasswordHelper
from fastapi_users_db_sqlalchemy import SQLAlchemyUserDatabase
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

import onyx.auth.users as users_module
import onyx.db.users as db_users_module
from onyx.auth.schemas import UserCreate
from onyx.auth.users import UserManager
from onyx.db.engine.async_sql_engine import get_async_session_context_manager
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccountType
from onyx.db.models import OAuthAccount, User
from onyx.db.permissions import lock_group_membership
from onyx.db.users import get_user_by_email, user_is_admin
from onyx.server.security.store import _build_env_defaults
from onyx.utils.variable_functionality import global_version
from tests.external_dependency_unit.conftest import delete_test_users_and_owned_rows

_PASSWORD = "Registration-Lock-1!"


@pytest.fixture
def email(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[str, None, None]:
    monkeypatch.setattr(users_module, "MULTI_TENANT", False)
    monkeypatch.setattr(
        users_module, "get_security_settings", lambda **_kwargs: _build_env_defaults()
    )
    monkeypatch.setattr(users_module, "workspace_invite_only_enabled", lambda: False)
    monkeypatch.setattr(users_module, "get_user_count", AsyncMock(return_value=5))
    address = f"lock-wait-{uuid4().hex}@example.com"
    yield address
    db_session.expire_all()
    user = get_user_by_email(address, db_session)
    if user is not None:
        delete_test_users_and_owned_rows(db_session, [user.id], [address])


def _add_placeholder(db_session: Session, email: str) -> None:
    """A permission-sync row: a sign-up upgrades it instead of inserting."""
    db_session.add(
        User(
            email=email,
            hashed_password="unused",
            is_active=True,
            account_type=AccountType.EXT_PERM_USER,
        )
    )
    db_session.commit()


async def _register(email: str, password: str = _PASSWORD) -> User:
    async with get_async_session_context_manager() as session:
        manager = UserManager(SQLAlchemyUserDatabase(session, User, OAuthAccount))
        return await manager.create(
            UserCreate(email=email, password=password), safe=True
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("placeholder", [False, True])
async def test_registration_waits_for_the_lock_off_the_event_loop(
    email: str,
    placeholder: bool,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if placeholder:
        _add_placeholder(db_session, email)

    # The same way FastAPI runs a sync `get_session` dependency.
    holder: AbstractAsyncContextManager[Session] = contextmanager_in_threadpool(
        get_session_with_current_tenant()
    )
    session = await holder.__aenter__()
    await asyncio.to_thread(lock_group_membership, session)

    loop = asyncio.get_running_loop()
    waiting = asyncio.Event()

    def signal_then_lock(waiter: Session) -> None:
        loop.call_soon_threadsafe(waiting.set)
        # Fail soon if the holder cannot let go.
        waiter.execute(text("SET LOCAL statement_timeout = '3s'"))
        lock_group_membership(waiter)
        waiter.execute(text("SET LOCAL statement_timeout = DEFAULT"))

    for module in (users_module, db_users_module):
        monkeypatch.setattr(module, "lock_group_membership", signal_then_lock)

    async def finish_the_holder() -> None:
        try:
            await waiting.wait()
        finally:
            await holder.__aexit__(None, None, None)

    finishing = asyncio.create_task(finish_the_holder())
    try:
        user = await _register(email)
    finally:
        waiting.set()
        await finishing

    assert user.email == email
    assert user.account_type == AccountType.STANDARD


def _waits_for_a_lock(db_session: Session) -> bool:
    waiting = db_session.scalar(text("SELECT count(*) FROM pg_locks WHERE NOT granted"))
    db_session.rollback()
    return bool(waiting)


@pytest.mark.asyncio
@pytest.mark.parametrize("overlap", [False, True])
async def test_only_one_registration_upgrades_a_placeholder(
    email: str,
    overlap: bool,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both sign-ups read the placeholder before either one writes. The first
    keeps the account and its password; the second gets the usual answer."""
    # Community has no seat lock, so only the row lock orders the upgrades.
    monkeypatch.setattr(global_version, "is_ee_version", lambda: False)
    _add_placeholder(db_session, email)
    first_password, second_password = "First-Password-1!", "Second-Password-2!"
    both_read = threading.Barrier(2)
    first_wrote = threading.Event()
    second_ended = threading.Event()
    upgrade = UserManager._upgrade_user_to_standard__sync
    assign = users_module._assign_default_groups__no_commit

    def ordered_upgrade(
        self: UserManager,
        user_id: UUID,
        user_create: UserCreate,
        is_first_user: bool,
        safe: bool,
    ) -> None:
        both_read.wait(timeout=20)
        is_first = user_create.password == first_password
        if not is_first:
            assert first_wrote.wait(timeout=20)
        try:
            upgrade(self, user_id, user_create, is_first_user, safe)
        finally:
            (first_wrote if is_first else second_ended).set()

    def assign_while_the_second_waits(
        session: Session, user: User, *, is_first_user: bool
    ) -> bool:
        if overlap and not first_wrote.is_set():
            # The first holds its locks and has not committed.
            session.flush()
            first_wrote.set()
            deadline = time.monotonic() + 10
            with get_session_with_current_tenant() as observer:
                while not (
                    second_ended.wait(timeout=0.02) or _waits_for_a_lock(observer)
                ):
                    assert time.monotonic() < deadline, "The second never started"
        return assign(session, user, is_first_user=is_first_user)

    monkeypatch.setattr(UserManager, "_upgrade_user_to_standard__sync", ordered_upgrade)
    monkeypatch.setattr(
        users_module,
        "_assign_default_groups__no_commit",
        assign_while_the_second_waits,
    )

    first, second = await asyncio.gather(
        _register(email, first_password),
        _register(email, second_password),
        return_exceptions=True,
    )

    assert isinstance(second, UserAlreadyExists), repr(second)
    assert isinstance(first, User), repr(first)
    db_session.expire_all()
    stored = get_user_by_email(email, db_session)
    assert stored is not None and stored.account_type == AccountType.STANDARD
    verified, _ = PasswordHelper().verify_and_update(
        first_password, stored.hashed_password
    )
    assert verified


@pytest.mark.asyncio
async def test_a_placeholder_added_after_the_seat_was_taken_is_upgraded(
    email: str, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sign-up takes the seat lock for a new user, then finds a placeholder
    that a permission sync just added. The upgrade takes the same lock."""
    monkeypatch.setattr(global_version, "is_ee_version", lambda: True)
    take_seat = users_module._take_new_user_seat

    async def take_seat_then_sync(session: AsyncSession) -> None:
        await take_seat(session)
        _add_placeholder(db_session, email)

    monkeypatch.setattr(users_module, "_take_new_user_seat", take_seat_then_sync)

    user = await _register(email)

    assert user.account_type == AccountType.STANDARD


def test_only_one_of_two_first_users_becomes_admin(
    email: str, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both counted the users before either one became an admin."""
    monkeypatch.setattr(users_module, "ADMIN_WAITS_FOR_VERIFICATION", False)
    emails = [email, f"second-{email}"]
    users = [
        User(email=address, hashed_password="unused", account_type=AccountType.STANDARD)
        for address in emails
    ]
    db_session.add_all(users)
    db_session.commit()

    # The database can already hold admins, so count only the users of this test.
    def admin_exists(session: Session, *, other_than: UUID) -> bool:
        return any(
            user_is_admin(session.get_one(User, user.id, populate_existing=True))
            for user in users
            if user.id != other_than
        )

    monkeypatch.setattr(users_module, "admin_exists", admin_exists)
    try:
        granted = [
            users_module._assign_default_groups(user, is_first_user=True)
            for user in users
        ]
        assert granted == [True, False]
    finally:
        delete_test_users_and_owned_rows(db_session, [u.id for u in users], emails)
