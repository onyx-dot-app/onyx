"""agent installation policy and user persona preference

persona.is_featured stays for the old pods of a rolling deploy;
alembic/pending/f3c1d2b4a5e6 drops it.

Revision ID: 2ed1f79bbf86
Revises: 129539374fe2
Create Date: 2026-12-18 11:10:27.244180

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "2ed1f79bbf86"
down_revision = "129539374fe2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    def change_persona() -> None:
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

    with_bounded_lock_wait(
        op.get_bind(), change_persona, "Adding the agent installation policy"
    )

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

    with_bounded_lock_wait(
        op.get_bind(), create_preferences, "Creating user_persona_preference"
    )
    # Each pin becomes an added agent.
    op.execute(
        "INSERT INTO user_persona_preference (user_id, persona_id, enabled) "
        "SELECT user_id, persona_id, true FROM user__pinned_persona"
    )


def downgrade() -> None:
    op.drop_table("user_persona_preference")

    def restore_persona() -> None:
        op.drop_column("persona__user_group", "installation_policy")
        op.execute(
            "UPDATE persona SET is_featured = "
            "installation_policy IN ('DEFAULT', 'REQUIRED')"
        )
        op.drop_column("persona", "installation_policy")

    with_bounded_lock_wait(
        op.get_bind(), restore_persona, "Restoring persona.is_featured"
    )
