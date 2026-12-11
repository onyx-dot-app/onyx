"""Editing or rotating a key recomputes its permissions: group-less keys with
a blank grant are repaired, and healthy keys keep the permissions they
already had."""

from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.db.api_key import (
    insert_api_key,
    regenerate_api_key,
    remove_api_key,
    update_api_key,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import User, User__UserGroup, UserGroup
from onyx.db.permissions import (
    lock_permission_recompute,
    recompute_user_permissions__no_commit,
)
from onyx.server.api_key.models import APIKeyArgs
from onyx.utils.threadpool_concurrency import run_in_background, wait_on_background
from tests.external_dependency_unit.conftest import wait_for_lock_waiter


def _basic_group_id(db_session: Session) -> int:
    """The seeded Basic default group — a key in it draws real grants, unlike a
    group-less key which falls back to the service-account chat scope."""
    group = db_session.scalar(
        select(UserGroup).where(
            UserGroup.name == "Basic", UserGroup.is_default.is_(True)
        )
    )
    assert group is not None
    return group.id


def _get_key_user(db_session: Session, user_id: UUID) -> User:
    user = db_session.scalar(
        select(User).where(User.id == user_id)  # ty: ignore[invalid-argument-type]
    )
    assert user is not None
    return user


def _blank_permissions(db_session: Session, user_id: UUID) -> User:
    user = _get_key_user(db_session, user_id)
    user.effective_permissions = []
    db_session.commit()
    return user


def test_update_repairs_legacy_limited_key(db_session: Session) -> None:
    args = APIKeyArgs(name="legacy-limited-update")
    descriptor = insert_api_key(db_session, args, user_id=None)
    user = _blank_permissions(db_session, descriptor.user_id)

    update_api_key(db_session, descriptor.api_key_id, args)

    db_session.refresh(user)
    assert user.effective_permissions == ["write:chat"]

    remove_api_key(db_session, descriptor.api_key_id)


def test_regenerate_repairs_legacy_limited_key(db_session: Session) -> None:
    args = APIKeyArgs(name="legacy-limited-regen")
    descriptor = insert_api_key(db_session, args, user_id=None)
    user = _blank_permissions(db_session, descriptor.user_id)

    regenerate_api_key(db_session, descriptor.api_key_id)

    db_session.refresh(user)
    assert user.effective_permissions == ["write:chat"]

    remove_api_key(db_session, descriptor.api_key_id)


def test_update_preserves_limited_key_permissions(db_session: Session) -> None:
    descriptor = insert_api_key(
        db_session,
        APIKeyArgs(name="limited-rename"),
        user_id=None,
    )
    user = _get_key_user(db_session, descriptor.user_id)
    assert user.effective_permissions == ["write:chat"]

    update_api_key(
        db_session,
        descriptor.api_key_id,
        APIKeyArgs(name="limited-renamed"),
    )

    db_session.refresh(user)
    assert user.effective_permissions == ["write:chat"]

    remove_api_key(db_session, descriptor.api_key_id)


def test_update_preserves_basic_key_permissions(db_session: Session) -> None:
    descriptor = insert_api_key(
        db_session,
        APIKeyArgs(name="basic-rename", group_ids=[_basic_group_id(db_session)]),
        user_id=None,
    )
    user = _get_key_user(db_session, descriptor.user_id)
    perms_before = list(user.effective_permissions)
    assert perms_before

    update_api_key(
        db_session,
        descriptor.api_key_id,
        APIKeyArgs(name="basic-renamed", group_ids=[_basic_group_id(db_session)]),
    )

    db_session.refresh(user)
    assert user.effective_permissions == perms_before

    remove_api_key(db_session, descriptor.api_key_id)


def test_update_group_change_swaps_permission_source(db_session: Session) -> None:
    descriptor = insert_api_key(
        db_session,
        APIKeyArgs(name="group-swap", group_ids=[_basic_group_id(db_session)]),
        user_id=None,
    )
    user = _get_key_user(db_session, descriptor.user_id)
    basic_perms = list(user.effective_permissions)
    assert basic_perms

    update_api_key(
        db_session,
        descriptor.api_key_id,
        APIKeyArgs(name="group-swap"),
    )
    db_session.refresh(user)
    assert user.effective_permissions == ["write:chat"]

    update_api_key(
        db_session,
        descriptor.api_key_id,
        APIKeyArgs(name="group-swap", group_ids=[_basic_group_id(db_session)]),
    )
    db_session.refresh(user)
    assert user.effective_permissions == basic_perms

    remove_api_key(db_session, descriptor.api_key_id)


def test_regenerate_preserves_basic_key_permissions(db_session: Session) -> None:
    descriptor = insert_api_key(
        db_session,
        APIKeyArgs(name="basic-regen", group_ids=[_basic_group_id(db_session)]),
        user_id=None,
    )
    user = _get_key_user(db_session, descriptor.user_id)
    perms_before = list(user.effective_permissions)
    assert perms_before

    regenerate_api_key(db_session, descriptor.api_key_id)

    db_session.refresh(user)
    assert user.effective_permissions == perms_before

    remove_api_key(db_session, descriptor.api_key_id)


def test_key_rename_during_a_permission_change_finishes(db_session: Session) -> None:
    """A permission change holds the permission lock and recomputes the key's
    user while an admin renames the key. The rename waits for the lock before
    it writes the user row, so both changes commit."""
    descriptor = insert_api_key(
        db_session, APIKeyArgs(name="rename-during-grant"), user_id=None
    )

    def rename() -> None:
        with get_session_with_current_tenant() as session:
            update_api_key(
                session, descriptor.api_key_id, APIKeyArgs(name="renamed-during-grant")
            )

    lock_permission_recompute(db_session)
    renamer = run_in_background(rename)
    wait_for_lock_waiter(db_session)
    recompute_user_permissions__no_commit(descriptor.user_id, db_session)
    db_session.commit()
    wait_on_background(renamer)

    remove_api_key(db_session, descriptor.api_key_id)


def test_key_edit_during_a_group_membership_removal_finishes(
    db_session: Session,
) -> None:
    """A group update removes the key's user from a group and is about to
    recompute while an admin edits the key's groups. The edit waits for the
    membership row without holding the permission lock, so both commit."""
    basic_group_id = _basic_group_id(db_session)
    args = APIKeyArgs(name="edit-during-removal", group_ids=[basic_group_id])
    descriptor = insert_api_key(db_session, args, user_id=None)

    def edit() -> None:
        with get_session_with_current_tenant() as session:
            update_api_key(session, descriptor.api_key_id, args)

    db_session.execute(
        delete(User__UserGroup).where(
            User__UserGroup.user_id == descriptor.user_id,
            User__UserGroup.user_group_id == basic_group_id,
        )
    )
    editor = run_in_background(edit)
    wait_for_lock_waiter(db_session)
    recompute_user_permissions__no_commit(descriptor.user_id, db_session)
    db_session.commit()
    wait_on_background(editor)

    remove_api_key(db_session, descriptor.api_key_id)
