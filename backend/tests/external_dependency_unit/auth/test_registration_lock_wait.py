"""A registration waits for the membership lock without blocking the event
loop. A request that holds the lock ends its transaction in its dependency
teardown, which the event loop runs. If the registration blocks the loop, the
two wait for each other until the lock timeout, and the registration fails."""

import asyncio
from collections.abc import Generator
from contextlib import AbstractAsyncContextManager
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.concurrency import contextmanager_in_threadpool
from fastapi_users_db_sqlalchemy import SQLAlchemyUserDatabase
from sqlalchemy import text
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
from onyx.db.users import get_user_by_email
from onyx.server.security.store import _build_env_defaults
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


@pytest.mark.asyncio
@pytest.mark.parametrize("placeholder", [False, True])
async def test_registration_waits_for_the_lock_off_the_event_loop(
    email: str,
    placeholder: bool,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if placeholder:
        # A permission-sync row: the sign-up upgrades it instead of inserting.
        db_session.add(
            User(
                email=email,
                hashed_password="unused",
                is_active=True,
                account_type=AccountType.EXT_PERM_USER,
            )
        )
        db_session.commit()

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

    monkeypatch.setattr(db_users_module, "lock_group_membership", signal_then_lock)

    async def finish_the_holder() -> None:
        try:
            await waiting.wait()
        finally:
            await holder.__aexit__(None, None, None)

    async def register() -> User:
        async with get_async_session_context_manager() as async_session:
            manager = UserManager(
                SQLAlchemyUserDatabase(async_session, User, OAuthAccount)
            )
            return await manager.create(
                UserCreate(email=email, password=_PASSWORD), safe=True
            )

    finishing = asyncio.create_task(finish_the_holder())
    try:
        user = await register()
    finally:
        waiting.set()
        await finishing

    assert user.email == email
    assert user.account_type == AccountType.STANDARD
