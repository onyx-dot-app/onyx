"""add the MCP form of a question request

A question request can show the form that an MCP server returns for a tool
call (form elicitation). The new column holds what the call sends back to
the server; the other questions leave it empty.

Revision ID: 5c1e7a9b3d20
Revises: a7c3e91d5b24
Create Date: 2026-12-09 16:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "5c1e7a9b3d20"
down_revision = "a7c3e91d5b24"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "question_request",
            sa.Column(
                "elicitation",
                postgresql.JSONB(astext_type=sa.Text()),
                nullable=True,
            ),
        ),
        "Adding question_request.elicitation",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("question_request", "elicitation"),
        "Dropping question_request.elicitation",
    )
