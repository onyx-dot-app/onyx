"""
Permission data access that is not part of a user row load. ``User`` maps the
granted permissions and the group-manager flag as SQL derived from group
memberships and grants (``onyx/db/models.py``).
"""

import hashlib
import struct
from collections.abc import Iterable
from typing import Any

from sqlalchemy import ColumnElement, exists, text
from sqlalchemy.orm import Session, defer

from onyx.db.enums import Permission
from onyx.db.models import PermissionGrant, User, User__UserGroup
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

# tenant-hashed so tenants don't block each other and the id can't collide with
# the other advisory locks in the codebase
_MEMBERSHIP_LOCK_NAMESPACE = "onyx_membership_lock"

# For a bulk User load that never reads permissions: the rows skip the two
# subqueries. No raiseload: the deferred state stays on the object, and a later
# lazy load in the same session (chat_session.user, persona.user) can return
# it to a permission check, which then loads the values in one query.
SKIP_USER_PERMISSIONS = (
    defer(User.effective_permissions),
    defer(User.is_group_manager),
)


def parse_permission_values(values: Iterable[str]) -> list[Permission]:
    """Parse stored permission strings into Permissions, dropping unknown values.

    Stored values are validated on write, so an unknown one means stale/corrupt
    data; we drop it (logged) rather than fail the read — dropping only ever
    narrows access, so it fails safe.
    """
    parsed: list[Permission] = []
    for value in values:
        try:
            parsed.append(Permission(value))
        except ValueError:
            logger.warning("Ignoring unknown permission value %r", value)
    return parsed


def holds_granted_permission(
    user_id: Any, permission: Permission
) -> ColumnElement[bool]:
    """Whether a group of the user grants ``permission`` itself. Implied
    permissions do not count, so use it only for a permission that nothing
    implies, such as FULL_ADMIN_PANEL_ACCESS."""
    membership = User__UserGroup.__table__.alias("admin_membership")
    grant = PermissionGrant.__table__.alias("admin_grant")
    return exists().where(
        membership.c.user_id == user_id,
        grant.c.group_id == membership.c.user_group_id,
        grant.c.permission == permission,
        grant.c.is_deleted.is_(False),
    )


def _membership_lock_id(tenant_id: str) -> int:
    digest = hashlib.sha256(
        f"{_MEMBERSHIP_LOCK_NAMESPACE}:{tenant_id}".encode()
    ).digest()
    return struct.unpack("q", digest[:8])[0]


def lock_group_membership(db_session: Session) -> None:
    """One lock for every membership write and grant write, admin access
    included, released on the caller's commit. Take it before the first read of
    state the write depends on, and before any write: a stale read misses a
    concurrent add, two removals each see the other survive, and two grant
    setters both insert the same grant. Splitting it per class would only buy a
    lock order to get wrong. It re-enters within one transaction."""
    # Bounded wait: a wedged holder should fail fast, not hang the request.
    db_session.execute(text("SET LOCAL lock_timeout = '10s'"))
    db_session.execute(
        text("SELECT pg_advisory_xact_lock(:lock_id)"),
        {"lock_id": _membership_lock_id(get_current_tenant_id())},
    )
    db_session.execute(text("SET LOCAL lock_timeout = DEFAULT"))
