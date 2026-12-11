"""
A user's granted permissions and group-manager flag, derived from group
memberships and permission grants when the user row loads.

``onyx/db/models.py`` maps both expressions on ``User`` as deferred columns, so
this module must not import the ORM models.
"""

import hashlib
import struct
from collections.abc import Iterable
from typing import Any

from sqlalchemy import (
    Boolean,
    ColumnElement,
    String,
    and_,
    case,
    column,
    exists,
    func,
    literal,
    select,
    table,
    text,
    type_coerce,
)
from sqlalchemy.dialects.postgresql import JSONB, aggregate_order_by
from sqlalchemy.orm import Session, undefer_group

from onyx.db.enums import AccountType, Permission
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

# tenant-hashed so tenants don't block each other and the id can't collide with
# the other advisory locks in the codebase
_MEMBERSHIP_LOCK_NAMESPACE = "onyx_membership_lock"

USER_PERMISSIONS_LOAD_GROUP = "user_permissions"
# Loads User.effective_permissions and User.is_group_manager with the user row.
# Without it, a read of either raises, so no path computes them one user at a time.
LOAD_USER_PERMISSIONS = undefer_group(USER_PERMISSIONS_LOAD_GROUP)

_membership = table(
    "user__user_group",
    column("user_id"),
    column("user_group_id"),
    column("is_manager", Boolean),
).alias("permission_membership")

_grant = table(
    "permission_grant",
    column("group_id"),
    column("permission", String),
    column("is_deleted", Boolean),
).alias("permission_source_grant")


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


def granted_permissions_expression(
    user_id: Any, account_type: Any
) -> ColumnElement[list[str]]:
    """The sorted, distinct permissions that the user's groups grant. A service
    account in no group gets write:chat (which implies read:chat at read time):
    it has no grants to draw chat scope from. Implied permissions expand at read
    time in ``get_effective_permissions``."""
    group_grants = (
        select(
            func.jsonb_agg(
                aggregate_order_by(_grant.c.permission.distinct(), _grant.c.permission)
            )
        )
        .select_from(
            _membership.join(
                _grant,
                and_(
                    _grant.c.group_id == _membership.c.user_group_id,
                    _grant.c.is_deleted.is_(False),
                ),
            )
        )
        .where(_membership.c.user_id == user_id)
        .scalar_subquery()
    )
    groupless_service_account = and_(
        account_type == AccountType.SERVICE_ACCOUNT,
        ~exists().where(_membership.c.user_id == user_id),
    )
    return type_coerce(
        func.coalesce(
            group_grants,
            case(
                (
                    groupless_service_account,
                    type_coerce(literal([Permission.WRITE_CHAT.value], JSONB), JSONB),
                ),
                else_=text("'[]'::jsonb"),
            ),
        ),
        JSONB,
    )


def holds_granted_permission(
    user_id: Any, permission: Permission
) -> ColumnElement[bool]:
    """Whether a group of the user grants ``permission`` itself. Implied
    permissions do not count, so use it only for a permission that nothing
    implies, such as FULL_ADMIN_PANEL_ACCESS."""
    return exists().where(
        _membership.c.user_id == user_id,
        _grant.c.group_id == _membership.c.user_group_id,
        _grant.c.permission == permission.value,
        _grant.c.is_deleted.is_(False),
    )


def is_group_manager_expression(user_id: Any) -> ColumnElement[bool]:
    """Whether the user manages any group, default groups included. The managed
    groups themselves are read live (``db/scoped_permissions.py``)."""
    return exists().where(
        _membership.c.user_id == user_id, _membership.c.is_manager.is_(True)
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
