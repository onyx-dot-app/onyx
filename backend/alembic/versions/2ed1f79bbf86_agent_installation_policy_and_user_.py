"""agent installation policy and user persona preference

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
        op.drop_column("persona", "is_featured")

    bind = op.get_bind()
    with_bounded_lock_wait(bind, change_persona, "Replacing persona.is_featured")
    with_bounded_lock_wait(
        bind,
        lambda: op.add_column(
            "persona__user_group",
            sa.Column("installation_policy", sa.String(), nullable=True),
        ),
        "Adding persona__user_group.installation_policy",
    )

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
    # Each pin becomes an added agent.
    op.execute(
        "INSERT INTO user_persona_preference (user_id, persona_id, enabled) "
        "SELECT user_id, persona_id, true FROM user__pinned_persona"
    )


def downgrade() -> None:
    op.drop_index(
        "ix_user_persona_preference_persona_id", table_name="user_persona_preference"
    )
    op.drop_table("user_persona_preference")

    def restore_persona() -> None:
        op.add_column(
            "persona",
            sa.Column(
                "is_featured",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        )
        op.execute(
            "UPDATE persona SET is_featured = TRUE "
            "WHERE installation_policy IN ('DEFAULT', 'REQUIRED')"
        )
        op.drop_column("persona", "installation_policy")

    bind = op.get_bind()
    with_bounded_lock_wait(
        bind,
        lambda: op.drop_column("persona__user_group", "installation_policy"),
        "Dropping persona__user_group.installation_policy",
    )
    with_bounded_lock_wait(bind, restore_persona, "Restoring persona.is_featured")
