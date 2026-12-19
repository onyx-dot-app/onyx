"""Drop persona.is_featured.

installation_policy replaced it in 2ed1f79bbf86, which copied each featured
agent to DEFAULT. The ORM no longer maps the column, so nothing reads or
writes it. Downgrade restores it from installation_policy.
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

revision = "f3c1d2b4a5e6"
down_revision = None


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("persona", "is_featured"),
        "Drop persona.is_featured",
    )


def downgrade() -> None:
    def restore() -> None:
        op.add_column(
            "persona",
            sa.Column(
                "is_featured", sa.Boolean(), nullable=False, server_default="false"
            ),
        )
        op.execute(
            "UPDATE persona SET is_featured = TRUE "
            "WHERE installation_policy IN ('DEFAULT', 'REQUIRED')"
        )

    with_bounded_lock_wait(op.get_bind(), restore, "Restore persona.is_featured")
