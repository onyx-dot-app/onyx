from collections.abc import Generator
from contextlib import contextmanager
from uuid import uuid4

from sqlalchemy import delete, event, select, update
from sqlalchemy.engine import Connection, Engine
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


def grant_only(
    db_session: Session, user: User, permissions: list[Permission]
) -> UserGroup:
    """Take ``user`` out of every group, the default ones too, and grant only
    ``permissions``. Remove the group with ``delete_grant_group``."""
    db_session.execute(
        delete(User__UserGroup).where(User__UserGroup.user_id == user.id)
    )
    return grant_through_group(db_session, user, permissions)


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


# The aliases of the two permission subqueries on User (onyx/db/models.py).
_PERMISSION_SUBQUERY_ALIASES = ("permission_source_grant", "manager_membership")


@contextmanager
def permission_queries() -> Generator[list[str], None, None]:
    """Collect every SQL statement inside the block that computes a user's
    permissions or manager flag: a User row load, a lazy relationship load, or a
    later read of a deferred value.

    Each User row load computes the permissions with two subqueries, and the
    `user-load-permissions` lint sees only direct selects. A path that loads
    many users (a group edit, a listing, an export) asserts with this helper
    that it computes no permissions beyond the users it checks. Such a path
    selects the columns it needs or passes `SKIP_USER_PERMISSIONS`."""
    statements: list[str] = []

    def record(
        _conn: Connection,
        _cursor: object,
        statement: str,
        *_args: object,
    ) -> None:
        if any(alias in statement for alias in _PERMISSION_SUBQUERY_ALIASES):
            statements.append(statement)

    event.listen(Engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(Engine, "before_cursor_execute", record)


def delete_grant_group(db_session: Session, group_id: int) -> None:
    db_session.execute(
        delete(PermissionGrant).where(PermissionGrant.group_id == group_id)
    )
    db_session.execute(
        delete(User__UserGroup).where(User__UserGroup.user_group_id == group_id)
    )
    db_session.execute(delete(UserGroup).where(UserGroup.id == group_id))
