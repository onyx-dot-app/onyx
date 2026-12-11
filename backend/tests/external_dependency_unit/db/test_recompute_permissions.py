"""LIMITED service accounts hold chat scope derived from their role, not
from groups, so any recompute converges them to it instead of wiping it."""

from collections.abc import Generator
from uuid import UUID

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ee.onyx.db.user_group import set_group_permissions_bulk__no_commit
from onyx.auth.permissions import NON_TOGGLEABLE_PERMISSIONS
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccountType, Permission
from onyx.db.models import PermissionGrant, User, User__UserGroup, UserGroup
from onyx.db.permissions import (
    recompute_permissions_for_group__no_commit,
    recompute_user_permissions__no_commit,
)
from onyx.db.users import DEFAULT_BASIC_GROUP_NAME, fetch_default_group
from onyx.utils.threadpool_concurrency import run_in_background, wait_on_background
from tests.external_dependency_unit.conftest import (
    create_test_user,
    delete_test_user,
    wait_for_lock_waiter,
)


def test_recompute_derives_limited_key_scope(db_session: Session) -> None:
    limited_key_user = create_test_user(
        db_session,
        "limited_key",
        assign_default_group=False,
        account_type=AccountType.SERVICE_ACCOUNT,
    )
    assert limited_key_user.effective_permissions == []

    recompute_user_permissions__no_commit(limited_key_user.id, db_session)
    db_session.commit()

    db_session.refresh(limited_key_user)
    assert limited_key_user.effective_permissions == ["write:chat"]


def test_recompute_batch_handles_mixed_users(db_session: Session) -> None:
    limited_key_user = create_test_user(
        db_session,
        "limited_key",
        assign_default_group=False,
        account_type=AccountType.SERVICE_ACCOUNT,
    )
    standard_user = create_test_user(db_session, "standard", assign_default_group=False)
    standard_user.effective_permissions = ["basic"]
    db_session.commit()

    user_ids: list[UUID] = [limited_key_user.id, standard_user.id]
    recompute_user_permissions__no_commit(user_ids, db_session)
    db_session.commit()

    db_session.refresh(limited_key_user)
    db_session.refresh(standard_user)
    assert limited_key_user.effective_permissions == ["write:chat"]
    # standard user is in no groups, so a recompute clears the stale grant
    assert standard_user.effective_permissions == []


def test_recompute_accepts_non_canonical_uuid_string(db_session: Session) -> None:
    """Postgres matches any valid UUID spelling, so the id keying must too — otherwise
    an uppercase/unhyphenated caller silently clears is_group_manager."""
    manager = create_test_user(db_session, "noncanon_mgr", assign_default_group=False)
    group = UserGroup(name=f"noncanon-{manager.id.hex[:10]}")
    db_session.add(group)
    db_session.flush()
    db_session.add(
        User__UserGroup(user_id=manager.id, user_group_id=group.id, is_manager=True)
    )
    db_session.commit()

    for spelling in (str(manager.id).upper(), manager.id.hex):
        manager.is_group_manager = False
        db_session.commit()

        recompute_user_permissions__no_commit(spelling, db_session)
        db_session.commit()

        db_session.refresh(manager)
        assert manager.is_group_manager is True, spelling


@pytest.fixture
def basic_member_in_group(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[tuple[User, UserGroup], None, None]:
    """A user in the Basic default group and in one more group."""
    user = create_test_user(db_session, "grant_race")
    group = UserGroup(name=f"grant-race-{user.id.hex[:10]}")
    db_session.add(group)
    db_session.flush()
    db_session.add(User__UserGroup(user_id=user.id, user_group_id=group.id))
    db_session.commit()
    try:
        yield user, group
    finally:
        db_session.rollback()
        db_session.execute(
            delete(PermissionGrant).where(PermissionGrant.group_id == group.id)
        )
        db_session.execute(
            delete(User__UserGroup).where(User__UserGroup.user_group_id == group.id)
        )
        db_session.execute(delete(UserGroup).where(UserGroup.id == group.id))
        delete_test_user(db_session, user)
        db_session.commit()


def test_grant_survives_a_concurrent_basic_group_recompute(
    db_session: Session, basic_member_in_group: tuple[User, UserGroup]
) -> None:
    """A recompute of the Basic group, which holds every user, runs while a
    grant to another group of the user is not yet committed. The recompute
    waits for the grant and keeps it."""
    user, group = basic_member_in_group
    basic_group_id = fetch_default_group(db_session, DEFAULT_BASIC_GROUP_NAME).id

    def recompute_basic_group() -> None:
        with get_session_with_current_tenant() as session:
            recompute_permissions_for_group__no_commit(basic_group_id, session)
            session.commit()

    set_group_permissions_bulk__no_commit(
        group.id, {Permission.MANAGE_CONNECTORS}, user.id, db_session
    )
    recompute = run_in_background(recompute_basic_group)
    wait_for_lock_waiter(db_session)
    db_session.commit()
    wait_on_background(recompute)

    db_session.refresh(user)
    assert Permission.MANAGE_CONNECTORS.value in user.effective_permissions


def test_concurrent_grants_of_a_new_permission_both_succeed(
    db_session: Session, basic_member_in_group: tuple[User, UserGroup]
) -> None:
    """Two admins grant the same permission to a group at once. The second
    waits for the first, sees its grant and does not insert it again."""
    user, group = basic_member_in_group
    user_id, group_id = user.id, group.id

    def grant_in_own_session() -> None:
        with get_session_with_current_tenant() as session:
            set_group_permissions_bulk__no_commit(
                group_id, {Permission.MANAGE_CONNECTORS}, user_id, session
            )
            session.commit()

    set_group_permissions_bulk__no_commit(
        group_id, {Permission.MANAGE_CONNECTORS}, user_id, db_session
    )
    second_grant = run_in_background(grant_in_own_session)
    wait_for_lock_waiter(db_session)
    db_session.commit()
    wait_on_background(second_grant)

    db_session.refresh(user)
    assert Permission.MANAGE_CONNECTORS.value in user.effective_permissions


def test_user_joining_basic_during_a_basic_grant_change_gets_the_grant(
    db_session: Session, basic_member_in_group: tuple[User, UserGroup]
) -> None:
    """A new user joins the Basic group while an admin's grant to Basic is not
    yet committed. The new user's recompute waits for the grant and holds it."""
    admin, _ = basic_member_in_group
    basic_group_id = fetch_default_group(db_session, DEFAULT_BASIC_GROUP_NAME).id
    enabled = {
        grant.permission
        for grant in db_session.scalars(
            select(PermissionGrant).where(
                PermissionGrant.group_id == basic_group_id,
                PermissionGrant.is_deleted.is_(False),
            )
        )
    } - NON_TOGGLEABLE_PERMISSIONS
    granted = next(
        permission
        for permission in (Permission.MANAGE_CONNECTORS, Permission.MANAGE_LLMS)
        if permission not in enabled
    )
    joined_ids: list[UUID] = []

    def join_basic() -> None:
        with get_session_with_current_tenant() as session:
            joined_ids.append(create_test_user(session, "joins_basic").id)

    try:
        set_group_permissions_bulk__no_commit(
            basic_group_id, enabled | {granted}, admin.id, db_session
        )
        joiner = run_in_background(join_basic)
        wait_for_lock_waiter(db_session)
        db_session.commit()
        wait_on_background(joiner)

        joined = db_session.get(User, joined_ids[0])
        assert joined is not None
        assert granted.value in joined.effective_permissions
    finally:
        db_session.rollback()
        set_group_permissions_bulk__no_commit(
            basic_group_id, enabled, admin.id, db_session
        )
        db_session.commit()
        joined_users = [db_session.get(User, user_id) for user_id in joined_ids]
        delete_test_user(db_session, *[u for u in joined_users if u is not None])
        db_session.commit()
