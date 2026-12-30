"""add the index integration kind

An ``index`` integration has only a manual OAuth client: users sign in to
it so that a personal index template can read the source with each user's
token. It has no MCP server, no tool and no API app, so it gives no actions.
The migration adds ``index`` to the kind check, and makes the kind row check
require no tool and no API app for it.

A downgrade deletes the ``index`` integrations first (their connections,
OAuth clients and grants go with them by cascade), because the old checks
and the old code cannot hold them, then gives back the old checks.

The DDL runs in one bounded lock wait (``with_bounded_lock_wait``): the
check changes lock ``integration``. The checks are added valid in the
migration transaction: (1) ``integration`` holds tens to hundreds of rows
per tenant. (2) Admins write it; a write that waits for the check does not
show to a user. (3) The migration runs once per tenant schema; each check
takes a bounded lock wait.

Revision ID: a1546e7aeaa5
Revises: 76405c729a67
Create Date: 2026-12-29 12:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "a1546e7aeaa5"
down_revision = "76405c729a67"
branch_labels = None
depends_on = None

_KIND_CHECK = "kind IN ('mcp', 'api', 'index')"
_OLD_KIND_CHECK = "kind IN ('mcp', 'api')"
_KIND_ROW_CHECK = (
    "CASE WHEN kind IN ('mcp', 'index') "
    "THEN num_nonnulls(tool_id, api_app_id) = 0 "
    "ELSE coalesce(tool_id, api_app_id) IS NOT NULL "
    "END"
)
_OLD_KIND_ROW_CHECK = (
    "CASE WHEN kind = 'mcp' "
    "THEN num_nonnulls(tool_id, api_app_id) = 0 "
    "ELSE coalesce(tool_id, api_app_id) IS NOT NULL "
    "END"
)


def _replace_checks(kind_check: str, kind_row_check: str) -> None:
    op.drop_constraint("ck_integration_kind", "integration", type_="check")
    op.create_check_constraint(  # migration-design: allow not-valid - integration holds tens to hundreds of rows per tenant; admins write it
        "ck_integration_kind", "integration", kind_check
    )
    op.drop_constraint("ck_integration_kind_row", "integration", type_="check")
    op.create_check_constraint(  # migration-design: allow not-valid - integration holds tens to hundreds of rows per tenant; admins write it
        "ck_integration_kind_row", "integration", kind_row_check
    )


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: _replace_checks(_KIND_CHECK, _KIND_ROW_CHECK),
        "Adding the index integration kind",
    )


def downgrade() -> None:
    op.get_bind().execute(sa.text("DELETE FROM integration WHERE kind = 'index'"))
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: _replace_checks(_OLD_KIND_CHECK, _OLD_KIND_ROW_CHECK),
        "Removing the index integration kind",
    )
