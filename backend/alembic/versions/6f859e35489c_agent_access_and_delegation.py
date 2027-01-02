"""agent access and delegation

The installation policy replaces persona.is_featured: each featured agent
becomes DEFAULT, and each pin becomes an added agent. Sharing replaces
persona.is_listed: an unlisted agent was hidden from everyone except its
owners, so each one becomes private and loses its user and group shares, and
its files are marked for a search permission sync, so former recipients stop
finding them in search. Each of them is then marked listed, so a downgrade
and a second upgrade change nothing.

The ORM no longer maps is_featured or is_listed. They stay, is_listed with a
server default, for the old pods of a rolling deploy;
alembic/pending/0c7e2f5b9a14 makes an agent that such a pod unlisted after
this revision private in the same way, then drops both.

Downgrade does not restore the deleted shares or the old is_public values.

Revision ID: 6f859e35489c
Revises: c4e1f7a2b9d3
Create Date: 2026-12-23 16:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "6f859e35489c"
down_revision = "c4e1f7a2b9d3"
branch_labels = None
depends_on = None

_UNLISTED = "SELECT id FROM persona WHERE is_listed IS FALSE"


def upgrade() -> None:
    bind = op.get_bind()

    # One unit that the bounded lock wait retries whole: it takes the table
    # lock first, so it holds no row lock while it waits, and a sharing save
    # (which locks an agent, then its files) cannot hold a lock that it needs.
    # A long save cannot hang the deploy. An old pod can unlist another agent
    # after this commits; that agent stays unlisted for
    # alembic/pending/0c7e2f5b9a14.
    def convert_persona() -> None:
        bind.execute(sa.text("LOCK TABLE persona IN ACCESS EXCLUSIVE MODE"))
        op.add_column(
            "persona",
            sa.Column(
                "installation_policy",
                sa.String(),
                nullable=False,
                server_default="AVAILABLE",
            ),
        )
        op.execute(
            "UPDATE persona SET installation_policy = 'DEFAULT' "
            "WHERE is_featured IS TRUE"
        )
        op.add_column(
            "persona__user_group",
            sa.Column("installation_policy", sa.String(), nullable=True),
        )
        op.add_column(
            "persona",
            sa.Column(
                "allow_delegation",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        )
        ids = list(bind.execute(sa.text(_UNLISTED)).scalars())
        if ids:
            for statement in (
                "UPDATE user_file SET needs_persona_sync = true WHERE id IN "
                "(SELECT user_file_id FROM persona__user_file "
                "WHERE persona_id = ANY(:ids))",
                "DELETE FROM persona__user WHERE persona_id = ANY(:ids)",
                "DELETE FROM persona__user_group WHERE persona_id = ANY(:ids)",
                "UPDATE persona SET is_public = false WHERE id = ANY(:ids)",
                "UPDATE persona SET is_listed = true WHERE id = ANY(:ids)",
            ):
                bind.execute(sa.text(statement), {"ids": ids})
        op.alter_column("persona", "is_listed", server_default=sa.true())

    with_bounded_lock_wait(bind, convert_persona, "Converting agent access")

    # The foreign keys lock user and persona.
    def create_preferences() -> None:
        op.create_table(
            "user_persona_preference",
            sa.Column(
                "user_id",
                sa.Uuid(),
                sa.ForeignKey("user.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column(
                "persona_id",
                sa.Integer(),
                sa.ForeignKey("persona.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column(
                "enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")
            ),
            sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index(
            "ix_user_persona_preference_persona_id",
            "user_persona_preference",
            ["persona_id"],
        )
        op.execute(
            "INSERT INTO user_persona_preference (user_id, persona_id, enabled) "
            "SELECT user_id, persona_id, true FROM user__pinned_persona"
        )

    with_bounded_lock_wait(bind, create_preferences, "Creating user_persona_preference")


def downgrade() -> None:
    op.drop_table("user_persona_preference")

    def restore_persona() -> None:
        op.alter_column("persona", "is_listed", server_default=None)
        op.drop_column("persona", "allow_delegation")
        op.drop_column("persona__user_group", "installation_policy")
        op.execute(
            "UPDATE persona SET is_featured = "
            "installation_policy IN ('DEFAULT', 'REQUIRED')"
        )
        op.drop_column("persona", "installation_policy")

    with_bounded_lock_wait(
        op.get_bind(), restore_persona, "Restoring the agent columns"
    )
