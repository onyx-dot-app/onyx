"""add reader_hints to index_attempt_error

Add index_attempt_errors.reader_hints: the users known to read the failed
document when it failed. Targeted re-index tries them to fetch the document
again.

The new nullable column needs an ACCESS EXCLUSIVE lock on index_attempt_errors.
Indexing workers write the table while they run. A bounded lock wait keeps
the stall short.

Revision ID: ee50cd20b2b7
Revises: 6fb778103ec0
Create Date: 2026-12-03 18:20:42.054098

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "ee50cd20b2b7"
down_revision = "6fb778103ec0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "index_attempt_errors",
            sa.Column("reader_hints", postgresql.ARRAY(sa.String()), nullable=True),
        ),
        "Adding index_attempt_errors.reader_hints",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("index_attempt_errors", "reader_hints"),
        "Dropping index_attempt_errors.reader_hints",
    )
