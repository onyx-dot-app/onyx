"""A key's permissions follow its groups: a group-less key holds the
service-account chat scope, and a key in a group holds that group's grants."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.api_key import (
    insert_api_key,
    regenerate_api_key,
    remove_api_key,
    update_api_key,
)
from onyx.db.models import User, UserGroup
from onyx.db.permissions import LOAD_USER_PERMISSIONS
from onyx.server.api_key.models import APIKeyArgs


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
    user = db_session.get(User, user_id, options=[LOAD_USER_PERMISSIONS])
    assert user is not None
    return user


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
    assert "basic" in perms_before
    assert "write:chat" not in perms_before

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
