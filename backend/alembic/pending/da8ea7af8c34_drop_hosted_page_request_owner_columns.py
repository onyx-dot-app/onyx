"""Drop the owner columns of hosted_page_request.

A data request runs on the login of the user who has the page open since
db6106743108, so no code reads or writes the owner of a request or the
owner's sign-in that a publish saw. The ORM no longer maps the three columns.
Downgrade restores them empty: a request with no owner does not run on the
earlier code until the page's owner turns it on.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

revision = "da8ea7af8c34"
down_revision = None

_COLUMNS = ("owner_id", "connection_id", "connection_enabled_at")


def upgrade() -> None:
    def drop_columns() -> None:
        for column in _COLUMNS:
            op.drop_column("hosted_page_request", column)

    with_bounded_lock_wait(
        op.get_bind(), drop_columns, "Drop hosted page request owner columns"
    )


def downgrade() -> None:
    def restore_columns() -> None:
        op.add_column(
            "hosted_page_request",
            sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=True),
        )
        op.add_column(
            "hosted_page_request",
            sa.Column("connection_id", sa.Integer(), nullable=True),
        )
        op.add_column(
            "hosted_page_request",
            sa.Column(
                "connection_enabled_at", sa.DateTime(timezone=True), nullable=True
            ),
        )

    with_bounded_lock_wait(
        op.get_bind(), restore_columns, "Restore hosted page request owner columns"
    )
