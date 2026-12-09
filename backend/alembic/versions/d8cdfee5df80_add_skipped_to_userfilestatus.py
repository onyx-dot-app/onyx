"""add skipped to userfilestatus

Revision ID: d8cdfee5df80
Revises: 1d78c0ca7853
Create Date: 2026-04-01 10:47:12.593950

"""

from alembic import op

from onyx.db.engine.migration_catalog import check_constraint_definitions

# revision identifiers, used by Alembic.
revision = "d8cdfee5df80"
down_revision = "1d78c0ca7853"
branch_labels = None
depends_on = None


TABLE = "user_file"
COLUMN = "status"
CONSTRAINT_NAME = "ck_user_file_status"

OLD_VALUES = ("PROCESSING", "INDEXING", "COMPLETED", "FAILED", "CANCELED", "DELETING")
NEW_VALUES = (
    "PROCESSING",
    "INDEXING",
    "COMPLETED",
    "SKIPPED",
    "FAILED",
    "CANCELED",
    "DELETING",
)


def _drop_status_check_constraint() -> None:
    definitions = check_constraint_definitions(op.get_bind(), TABLE)
    for constraint_name, definition in definitions.items():
        if COLUMN in definition:
            op.drop_constraint(constraint_name, TABLE, type_="check")


def upgrade() -> None:
    _drop_status_check_constraint()
    in_clause = ", ".join(f"'{v}'" for v in NEW_VALUES)
    op.create_check_constraint(CONSTRAINT_NAME, TABLE, f"{COLUMN} IN ({in_clause})")


def downgrade() -> None:
    op.execute(f"UPDATE {TABLE} SET {COLUMN} = 'COMPLETED' WHERE {COLUMN} = 'SKIPPED'")
    _drop_status_check_constraint()
    in_clause = ", ".join(f"'{v}'" for v in OLD_VALUES)
    op.create_check_constraint(CONSTRAINT_NAME, TABLE, f"{COLUMN} IN ({in_clause})")
