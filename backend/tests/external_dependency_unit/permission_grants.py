from collections.abc import Generator
from contextlib import contextmanager
from uuid import UUID, uuid4

from sqlalchemy import delete, event, select, update
from sqlalchemy.orm import Session

from onyx.db.enums import GrantSource, Permission
from onyx.db.models import PermissionGrant, User, User__UserGroup, UserGroup


def grant_through_group(
    db_session: Session,
    user: User,
    permissions: list[Permission],
    *,
    is_manager: bool = False,
) -> UserGroup:
    """Put ``user`` in a new group that grants ``permissions``, flush, and load the
    user's permissions. Permissions come only from group grants, so a test that
    relies on what the database holds needs a real grant. Remove the group with
    ``delete_grant_group``."""
    group = UserGroup(name=f"test-grants-{uuid4().hex[:10]}")
    db_session.add(group)
    db_session.flush()
    db_session.add_all(
        PermissionGrant(
            group_id=group.id, permission=permission, grant_source=GrantSource.USER
        )
        for permission in permissions
    )
    db_session.add(
        User__UserGroup(user_id=user.id, user_group_id=group.id, is_manager=is_manager)
    )
    db_session.flush()
    db_session.refresh(user, ["effective_permissions", "is_group_manager"])
    return group


def manage_default_groups(db_session: Session, user: User) -> None:
    """Make ``user`` a manager of its default groups, flush, and reload the user's
    permissions. The user then passes the manager route gate, but manages no
    group in scope: default groups never count as managed."""
    db_session.execute(
        update(User__UserGroup)
        .where(
            User__UserGroup.user_id == user.id,
            User__UserGroup.user_group_id.in_(
                select(UserGroup.id).where(UserGroup.is_default.is_(True))
            ),
        )
        .values(is_manager=True)
    )
    db_session.flush()
    db_session.refresh(user, ["effective_permissions", "is_group_manager"])


@contextmanager
def users_loaded_with_permissions() -> Generator[list[UUID], None, None]:
    """Collect the id of every User row that loads its permissions inside the
    block, by any query or lazy relationship load.

    Each User row load computes the permissions with two subqueries, and the
    `user-load-permissions` lint sees only direct selects. A path that loads
    many users (a group edit, a listing, an export) asserts with this helper
    that it loads permissions only for the users it checks, for example only the
    acting user. Such a path selects the columns it needs or passes
    `SKIP_USER_PERMISSIONS`."""
    loaded: list[UUID] = []

    def record(user: User, _context: object) -> None:
        if "effective_permissions" in user.__dict__:
            loaded.append(user.id)

    event.listen(User, "load", record)
    try:
        yield loaded
    finally:
        event.remove(User, "load", record)


def delete_grant_group(db_session: Session, group_id: int) -> None:
    db_session.execute(
        delete(PermissionGrant).where(PermissionGrant.group_id == group_id)
    )
    db_session.execute(
        delete(User__UserGroup).where(User__UserGroup.user_group_id == group_id)
    )
    db_session.execute(delete(UserGroup).where(UserGroup.id == group_id))
