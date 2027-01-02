"""A user's permissions and manager flag come from group memberships and
grants as they are committed when the user row loads. Plain row writes, with
no helper in between, change them on the next load, and every reload of the
row (refresh, expiry, rollback) reads them again."""

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import UUID, uuid4

import pytest
from fastapi_users_db_sqlalchemy import SQLAlchemyUserDatabase
from sqlalchemy import Table, create_engine, delete, event, text, update
from sqlalchemy.orm import Session

from ee.onyx.db.scim import ScimDAL
from ee.onyx.db.user_group import set_group_permissions_bulk__no_commit
from onyx.auth.api_key import hash_api_key
from onyx.auth.pat import hash_pat
from onyx.auth.permissions import has_permission
from onyx.db.api_key import fetch_api_key_auth_result, insert_api_key, remove_api_key
from onyx.db.engine.async_sql_engine import get_async_session_context_manager
from onyx.db.engine.sql_engine import (
    SYNC_DB_API,
    build_connection_string,
    get_session_with_current_tenant,
)
from onyx.db.enums import AccountType, GrantSource, Permission, PermissionAuthority
from onyx.db.models import (
    Base,
    OAuthAccount,
    PermissionGrant,
    PersonalAccessToken,
    User,
    User__UserGroup,
    UserGroup,
)
from onyx.db.pat import create_pat, resolve_pat
from onyx.db.users import (
    get_active_admin_users,
    get_all_users,
    is_limited_user,
    user_is_admin,
)
from onyx.server.api_key.models import APIKeyArgs
from onyx.utils.threadpool_concurrency import run_in_background, wait_on_background
from tests.external_dependency_unit.conftest import (
    create_test_user,
    delete_test_user,
    wait_for_lock_waiter,
)
from tests.external_dependency_unit.db.shard_test_utils import temporary_database


def _load(user_id: UUID) -> User:
    """The user as a new request sees it."""
    with get_session_with_current_tenant() as session:
        user = session.get(User, user_id)
        assert user is not None
        return user


def _grant(session: Session, group_id: int, permission: Permission) -> None:
    session.add(
        PermissionGrant(
            group_id=group_id, permission=permission, grant_source=GrantSource.USER
        )
    )


@pytest.fixture
def groups(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[list[UserGroup], None, None]:
    """Two empty groups that the test owns."""
    created = [
        UserGroup(name=f"read-time-{index}-{uuid4().hex[:10]}") for index in (1, 2)
    ]
    db_session.add_all(created)
    db_session.commit()
    group_ids = [group.id for group in created]
    try:
        yield created
    finally:
        db_session.rollback()
        db_session.execute(
            delete(PermissionGrant).where(PermissionGrant.group_id.in_(group_ids))
        )
        db_session.execute(
            delete(User__UserGroup).where(User__UserGroup.user_group_id.in_(group_ids))
        )
        db_session.execute(delete(UserGroup).where(UserGroup.id.in_(group_ids)))
        db_session.commit()


@pytest.fixture
def member(db_session: Session) -> Generator[User, None, None]:
    """A user in the Basic default group only."""
    user = create_test_user(db_session, "read_time")
    try:
        yield user
    finally:
        db_session.rollback()
        delete_test_user(db_session, user)
        db_session.commit()


def test_grant_and_revoke_apply_on_the_next_load(
    db_session: Session, groups: list[UserGroup], member: User
) -> None:
    group = groups[0]
    db_session.add(User__UserGroup(user_id=member.id, user_group_id=group.id))
    _grant(db_session, group.id, Permission.MANAGE_CONNECTORS)
    db_session.commit()

    assert Permission.MANAGE_CONNECTORS.value in _load(member.id).effective_permissions

    db_session.execute(
        update(PermissionGrant)
        .where(PermissionGrant.group_id == group.id)
        .values(is_deleted=True)
    )
    db_session.commit()

    assert (
        Permission.MANAGE_CONNECTORS.value not in _load(member.id).effective_permissions
    )


def test_membership_add_and_remove_apply_on_the_next_load(
    db_session: Session, groups: list[UserGroup], member: User
) -> None:
    group = groups[0]
    _grant(db_session, group.id, Permission.MANAGE_LLMS)
    db_session.commit()
    assert Permission.MANAGE_LLMS.value not in _load(member.id).effective_permissions

    db_session.add(User__UserGroup(user_id=member.id, user_group_id=group.id))
    db_session.commit()
    assert Permission.MANAGE_LLMS.value in _load(member.id).effective_permissions

    db_session.execute(
        delete(User__UserGroup).where(
            User__UserGroup.user_id == member.id,
            User__UserGroup.user_group_id == group.id,
        )
    )
    db_session.commit()
    assert Permission.MANAGE_LLMS.value not in _load(member.id).effective_permissions


def test_manager_edge_sets_the_flag_and_scoped_authority(
    db_session: Session, groups: list[UserGroup], member: User
) -> None:
    group = groups[0]
    db_session.add(
        User__UserGroup(user_id=member.id, user_group_id=group.id, is_manager=True)
    )
    db_session.commit()

    manager = _load(member.id)
    assert manager.is_group_manager is True
    assert (
        has_permission(manager, Permission.MANAGE_CONNECTORS)
        is PermissionAuthority.SCOPED
    )

    db_session.execute(
        update(User__UserGroup)
        .where(User__UserGroup.user_id == member.id)
        .values(is_manager=False)
    )
    db_session.commit()

    former_manager = _load(member.id)
    assert former_manager.is_group_manager is False
    assert (
        has_permission(former_manager, Permission.MANAGE_CONNECTORS)
        is PermissionAuthority.NONE
    )


def test_a_grant_from_another_session_applies_once_it_commits(
    db_session: Session, groups: list[UserGroup], member: User
) -> None:
    """A membership and a grant written by different sessions, in either commit
    order, both count on the next load: nothing has to recompute the user."""
    group = groups[0]
    _grant(db_session, group.id, Permission.MANAGE_DOCUMENT_SETS)
    db_session.flush()

    with get_session_with_current_tenant() as joiner:
        joiner.add(User__UserGroup(user_id=member.id, user_group_id=group.id))
        joiner.commit()

    db_session.commit()

    assert (
        Permission.MANAGE_DOCUMENT_SETS.value in _load(member.id).effective_permissions
    )


def test_memberships_from_two_sessions_both_count(
    db_session: Session, groups: list[UserGroup], member: User
) -> None:
    """Two sessions each add the user to a group. The next load holds the
    grants of both."""
    first, second = groups
    _grant(db_session, first.id, Permission.MANAGE_CONNECTORS)
    _grant(db_session, second.id, Permission.MANAGE_LLMS)
    db_session.commit()

    db_session.add(User__UserGroup(user_id=member.id, user_group_id=first.id))
    db_session.flush()
    with get_session_with_current_tenant() as other_admin:
        other_admin.add(User__UserGroup(user_id=member.id, user_group_id=second.id))
        other_admin.commit()
    db_session.commit()

    granted = _load(member.id).effective_permissions
    assert Permission.MANAGE_CONNECTORS.value in granted
    assert Permission.MANAGE_LLMS.value in granted


def test_concurrent_grants_of_a_new_permission_both_succeed(
    db_session: Session, groups: list[UserGroup], member: User
) -> None:
    """Two admins grant the same permission to a group at once. The second
    waits for the first, sees its grant and does not insert it again."""
    group_id, member_id = groups[0].id, member.id
    db_session.add(User__UserGroup(user_id=member_id, user_group_id=group_id))
    db_session.commit()

    def grant_in_own_session() -> None:
        with get_session_with_current_tenant() as session:
            set_group_permissions_bulk__no_commit(
                group_id, {Permission.MANAGE_CONNECTORS}, member_id, session
            )
            session.commit()

    set_group_permissions_bulk__no_commit(
        group_id, {Permission.MANAGE_CONNECTORS}, member_id, db_session
    )
    second_grant = run_in_background(grant_in_own_session)
    wait_for_lock_waiter(db_session)
    db_session.commit()
    wait_on_background(second_grant)

    assert Permission.MANAGE_CONNECTORS.value in _load(member_id).effective_permissions


def test_service_account_holds_chat_scope_only_without_a_group(
    db_session: Session, groups: list[UserGroup]
) -> None:
    service_account = create_test_user(
        db_session,
        "read_time_key",
        account_type=AccountType.SERVICE_ACCOUNT,
        assign_default_group=False,
    )
    try:
        assert service_account.effective_permissions == [Permission.WRITE_CHAT.value]
        assert not is_limited_user(service_account)

        empty_group, granting_group = groups
        db_session.add(
            User__UserGroup(user_id=service_account.id, user_group_id=empty_group.id)
        )
        db_session.commit()
        in_empty_group = _load(service_account.id)
        assert in_empty_group.effective_permissions == []
        assert is_limited_user(in_empty_group)

        _grant(db_session, granting_group.id, Permission.MANAGE_LLMS)
        db_session.add(
            User__UserGroup(user_id=service_account.id, user_group_id=granting_group.id)
        )
        db_session.commit()
        assert _load(service_account.id).effective_permissions == [
            Permission.MANAGE_LLMS.value
        ]
    finally:
        db_session.rollback()
        delete_test_user(db_session, service_account)
        db_session.commit()


def test_active_admins_follow_admin_group_membership(db_session: Session) -> None:
    admin = create_test_user(db_session, "read_time_admin", is_admin=True)
    try:
        assert admin.id in {user.id for user in get_active_admin_users(db_session)}

        db_session.execute(
            delete(User__UserGroup).where(User__UserGroup.user_id == admin.id)
        )
        db_session.commit()
        assert admin.id not in {user.id for user in get_active_admin_users(db_session)}
    finally:
        db_session.rollback()
        delete_test_user(db_session, admin)
        db_session.commit()


def test_every_reload_of_a_loaded_user_reads_its_permissions(
    db_session: Session, groups: list[UserGroup], member: User
) -> None:
    """A refresh, an expiry after a commit, and a rollback each reload the row,
    and the reload reads the permissions again instead of dropping them."""
    group = groups[0]
    user = db_session.get(User, member.id)
    assert user is not None
    db_session.add(User__UserGroup(user_id=user.id, user_group_id=group.id))
    _grant(db_session, group.id, Permission.MANAGE_LLMS)
    db_session.flush()

    db_session.refresh(user)
    assert Permission.MANAGE_LLMS.value in user.effective_permissions

    db_session.expire(user)
    assert Permission.MANAGE_LLMS.value in user.effective_permissions

    db_session.rollback()
    assert Permission.MANAGE_LLMS.value not in user.effective_permissions
    assert user.is_group_manager is False


def test_a_bulk_load_skips_permissions_and_a_late_read_still_works(
    member: User,
) -> None:
    """A list that does not need permissions leaves the subqueries out of its
    statement. A later read on one listed user, such as a permission check on a
    user that a lazy load returns from the session, loads them."""
    statements: list[str] = []

    def capture(statement: str, **_event: object) -> None:
        statements.append(statement)

    with get_session_with_current_tenant() as session:
        engine = session.get_bind()
        event.listen(engine, "before_cursor_execute", capture, named=True)
        try:
            listed = next(
                user for user in get_all_users(session) if user.id == member.id
            )
        finally:
            event.remove(engine, "before_cursor_execute", capture)
        user_listing = [sql for sql in statements if 'FROM "user"' in sql]
        assert user_listing
        assert not any("permission_grant" in sql for sql in user_listing)
        assert not any("is_manager" in sql for sql in user_listing)

        assert listed.effective_permissions == member.effective_permissions
        assert listed.is_group_manager is False

        with_permissions = next(
            user
            for user in get_all_users(session, with_permissions=True)
            if user.id == member.id
        )
        assert with_permissions.effective_permissions == member.effective_permissions


def test_a_scim_rename_and_reactivation_keeps_permissions_readable(
    member: User,
) -> None:
    """The rename reloads the row under a lock; the privileged-account check
    that follows reads the permissions of the reloaded row."""
    with get_session_with_current_tenant() as session:
        dal = ScimDAL(session)
        user = dal.get_user(member.id)
        assert user is not None
        dal.update_user(
            user, email=f"renamed_{uuid4().hex[:8]}@example.com", is_active=True
        )
        assert user_is_admin(user) is False
        assert user.effective_permissions == member.effective_permissions
        session.rollback()


@pytest.mark.asyncio
async def test_user_database_writes_keep_permissions_readable(
    member: User,
) -> None:
    """OAuth token refresh, JWT expiry sync and SSO account linking write the
    user through the user database, which commits and refreshes the row; the
    permission checks of the same request then read the refreshed row."""
    async with get_async_session_context_manager() as session:
        user_db = SQLAlchemyUserDatabase(session, User, OAuthAccount)
        user = await user_db.get(member.id)
        assert user is not None
        await user_db.update(
            user, {"oidc_expiry": datetime(2099, 1, 1, tzinfo=timezone.utc)}
        )
        assert user.effective_permissions == member.effective_permissions
        user = await user_db.add_oauth_account(
            user,
            {
                "oauth_name": "read-time-test",
                "access_token": "unused",
                "account_id": uuid4().hex,
                "account_email": user.email,
            },
        )
        assert user.effective_permissions == member.effective_permissions
        assert user.is_group_manager is False
        await user_db.update(user, {"oidc_expiry": None})


async def _load_through_auth(member: User, raw_pat: str, raw_key: str) -> list[User]:
    """The user that each request loader returns, each in its own session."""
    loaded: list[User] = []
    async with get_async_session_context_manager() as session:
        by_id = await SQLAlchemyUserDatabase(session, User, OAuthAccount).get(member.id)
        assert by_id is not None
        loaded.append(by_id)
    async with get_async_session_context_manager() as session:
        pat_result = await resolve_pat(hash_pat(raw_pat), session)
        assert pat_result is not None
        loaded.append(pat_result.user)
    async with get_async_session_context_manager() as session:
        key_result = await fetch_api_key_auth_result(hash_api_key(raw_key), session)
        assert key_result is not None
        loaded.append(key_result.user)
    return loaded


@pytest.mark.asyncio
async def test_auth_loaders_read_permissions_in_the_user_statement(
    db_session: Session, member: User
) -> None:
    """Each loader that resolves the caller of a request reads the permissions
    in the statement that loads the user, so a request makes no extra round
    trip for them."""
    key = insert_api_key(db_session, APIKeyArgs(name="read-time-loader"), user_id=None)
    pat, raw_pat = create_pat(db_session, member.id, "read-time-loader", None)
    db_session.commit()
    expected = list(member.effective_permissions)
    statements: list[str] = []

    def capture(statement: str, **_event: object) -> None:
        statements.append(statement)

    async with get_async_session_context_manager() as session:
        engine = session.bind.sync_engine
    event.listen(engine, "before_cursor_execute", capture, named=True)
    try:
        assert key.api_key is not None
        *member_loads, key_user = await _load_through_auth(member, raw_pat, key.api_key)

        for user in member_loads:
            assert user.effective_permissions == expected
            assert user.is_group_manager is False
        assert key_user.effective_permissions == [Permission.WRITE_CHAT.value]

        permission_reads = [sql for sql in statements if "permission_grant" in sql]
        assert len(permission_reads) == 3
        assert all('"user"' in sql for sql in permission_reads)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
        # resolve_pat updates last_used_at in a task. The delete below blocks the
        # event loop, so a row lock that the task still holds is never released.
        await asyncio.gather(*asyncio.all_tasks() - {asyncio.current_task()})
        db_session.rollback()
        db_session.execute(
            delete(PersonalAccessToken).where(PersonalAccessToken.id == pat.id)
        )
        db_session.commit()
        remove_api_key(db_session, key.api_key_id)


@pytest.mark.asyncio
async def test_a_user_created_at_sign_up_has_its_permissions_loaded(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    """Sign-up paths (password, OAuth, SAML, JWT provisioning) return the user
    that the user database created, and the first permission check reads it."""
    async with get_async_session_context_manager() as session:
        created = await SQLAlchemyUserDatabase(session, User, OAuthAccount).create(
            {
                "email": f"read_time_signup_{uuid4().hex[:8]}@example.com",
                "hashed_password": "unused",
                "account_type": AccountType.STANDARD,
            }
        )
    try:
        assert created.effective_permissions == []
        assert created.is_group_manager is False
    finally:
        delete_test_user(db_session, created)
        db_session.commit()


def test_permissions_are_read_from_the_tenant_schema() -> None:
    """A multi-tenant session addresses its tenant through schema translation.
    The permission subqueries must read that tenant's memberships and grants,
    not another schema's."""
    tenant = "tenant_read_time"
    tables = {
        Base.metadata.tables[name]
        for name in (
            "user",
            "oauth_account",
            "user__pinned_persona",
            "user__user_group",
            "permission_grant",
            "user_sign_in_method",
        )
    }
    pending = list(tables)
    while pending:
        table = pending.pop()
        for foreign_key in table.foreign_keys:
            dependency = foreign_key.column.table
            assert isinstance(dependency, Table)
            if dependency not in tables:
                tables.add(dependency)
                pending.append(dependency)

    with contextmanager(temporary_database)("read_time_tenant") as database:
        engine = create_engine(build_connection_string(db_api=SYNC_DB_API, db=database))
        try:
            with engine.begin() as connection:
                connection.execute(text(f'CREATE SCHEMA "{tenant}"'))
            tenant_engine = engine.execution_options(
                schema_translate_map={None: tenant}
            )
            Base.metadata.create_all(tenant_engine, tables=list(tables))

            with Session(tenant_engine) as session:
                user = User(
                    id=uuid4(),
                    email="tenant-member@example.com",
                    hashed_password="unused",
                    is_active=True,
                    is_verified=True,
                    is_superuser=False,
                    account_type=AccountType.STANDARD,
                )
                group = UserGroup(name="tenant-group")
                session.add_all([user, group])
                session.flush()
                session.add(User__UserGroup(user_id=user.id, user_group_id=group.id))
                _grant(session, group.id, Permission.MANAGE_LLMS)
                session.commit()
                user_id = user.id

            with Session(tenant_engine) as session:
                loaded = session.get(User, user_id)
                assert loaded is not None
                assert loaded.effective_permissions == [Permission.MANAGE_LLMS.value]
                assert loaded.is_group_manager is False
        finally:
            engine.dispose()
