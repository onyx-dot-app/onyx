"""Drop persona.is_listed.

Sharing replaced agent unlisting in 6f859e35489c, which made each unlisted
agent private. The ORM no longer maps the column, so nothing reads or writes
it. Downgrade restores it with every agent listed.
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

revision = "0c7e2f5b9a14"
down_revision = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("persona", "is_listed"),
        "Drop persona.is_listed",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "persona",
            sa.Column(
                "is_listed", sa.Boolean(), nullable=False, server_default=sa.true()
            ),
        ),
        "Restore persona.is_listed",
    )
