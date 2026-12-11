from uuid import uuid4

from sqlalchemy import delete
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


def delete_grant_group(db_session: Session, group_id: int) -> None:
    db_session.execute(
        delete(PermissionGrant).where(PermissionGrant.group_id == group_id)
    )
    db_session.execute(
        delete(User__UserGroup).where(User__UserGroup.user_group_id == group_id)
    )
    db_session.execute(delete(UserGroup).where(UserGroup.id == group_id))
