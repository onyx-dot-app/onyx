"""Drop persona.is_listed and persona.is_featured.

6f859e35489c replaced is_featured with installation_policy, and is_listed
with sharing: it made each unlisted agent private and marked it listed. An
old pod of that rolling deploy could still unlist an agent after it ran, also
for longer than one deploy when a release is rolled back without a database
downgrade. An agent that is unlisted now becomes private in the same way: it
loses its user and group shares, and its files are marked for a search
permission sync. Then the columns go. Known cost: an agent that an admin
shared again on the new version after such an unlist becomes private once
more. That is the safe direction, as the last unlist asked to hide it.
Downgrade restores is_listed with every agent listed, and is_featured from
installation_policy.
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

revision = "0c7e2f5b9a14"
down_revision = None


_UNLISTED = "SELECT id FROM persona WHERE is_listed IS FALSE"


def upgrade() -> None:
    bind = op.get_bind()

    # One unit that the bounded lock wait retries whole: it takes the table
    # lock that the drop needs first, so it holds no row lock while it waits,
    # and a sharing save (which locks an agent, then its files) cannot hold a
    # lock that it needs. A long save cannot hang the deploy.
    def convert_and_drop() -> None:
        bind.execute(sa.text("LOCK TABLE persona IN ACCESS EXCLUSIVE MODE"))
        ids = list(bind.execute(sa.text(_UNLISTED)).scalars())
        if ids:
            for statement in (
                "UPDATE user_file SET needs_persona_sync = true WHERE id IN "
                "(SELECT user_file_id FROM persona__user_file "
                "WHERE persona_id = ANY(:ids))",
                "DELETE FROM persona__user WHERE persona_id = ANY(:ids)",
                "DELETE FROM persona__user_group WHERE persona_id = ANY(:ids)",
                "UPDATE persona SET is_public = false WHERE id = ANY(:ids)",
            ):
                bind.execute(sa.text(statement), {"ids": ids})
        op.drop_column("persona", "is_listed")
        op.drop_column("persona", "is_featured")

    with_bounded_lock_wait(
        bind,
        convert_and_drop,
        "Converting unlisted agents and dropping persona.is_listed and is_featured",
    )


def downgrade() -> None:
    def restore() -> None:
        op.add_column(
            "persona",
            sa.Column(
                "is_listed", sa.Boolean(), nullable=False, server_default=sa.true()
            ),
        )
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

    with_bounded_lock_wait(
        op.get_bind(), restore, "Restoring persona.is_listed and is_featured"
    )
