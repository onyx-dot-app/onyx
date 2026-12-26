"""widen document source columns for jira_service_management

DocumentSource is stored as a non-native enum, so each column is a VARCHAR
sized to the longest value at table creation. ``jira_service_management`` is
longer than ``google_cloud_storage``.

Revision ID: a1c8e4b27f90
Revises: 6df789784adb
Create Date: 2026-12-26 18:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "a1c8e4b27f90"
down_revision = "6df789784adb"
branch_labels = None
depends_on = None

# len("google_cloud_storage")
_OLD_LENGTH = 20
# Fits ``jira_service_management`` and leaves room for later source names.
_NEW_LENGTH = 50

_COLUMNS: tuple[tuple[str, str, bool], ...] = (
    ("hierarchy_node", "source", False),
    ("tag", "source", True),
    ("connector", "source", True),
    ("credential", "source", True),
    ("credential_capability_report", "source", False),
    ("connector_event_inbox", "source", False),
)


def upgrade() -> None:
    bind = op.get_bind()
    for table, column, nullable in _COLUMNS:
        with_bounded_lock_wait(
            bind,
            lambda table=table, column=column, nullable=nullable: op.alter_column(
                table,
                column,
                type_=sa.String(length=_NEW_LENGTH),
                existing_type=sa.String(length=_OLD_LENGTH),
                existing_nullable=nullable,
            ),
            f"Widen {table}.{column} for longer DocumentSource values",
        )


def downgrade() -> None:
    bind = op.get_bind()
    for table, column, nullable in _COLUMNS:
        op.execute(
            sa.text(
                f"UPDATE {table} SET {column} = 'jira' "
                f"WHERE {column} = 'jira_service_management'"
            )
        )
        with_bounded_lock_wait(
            bind,
            lambda table=table, column=column, nullable=nullable: op.alter_column(
                table,
                column,
                type_=sa.String(length=_OLD_LENGTH),
                existing_type=sa.String(length=_NEW_LENGTH),
                existing_nullable=nullable,
            ),
            f"Narrow {table}.{column} after removing jira_service_management",
        )
