"""Drop the empty preset app tables and links.

Revision a7c4e2f9b1d3 deleted the preset and URL-pattern apps. The catalog
and API integrations no longer read or write the old tables or links.
Each link and child row requires an external_app row, so an empty parent
means the downgrade can restore the schema without losing any data.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

revision = "a15a3e30b711"
down_revision = "9acfacfa1eb2"


def upgrade() -> None:
    bind = op.get_bind()

    def drop_apps() -> None:
        bind.execute(sa.text("LOCK TABLE external_app IN ACCESS EXCLUSIVE MODE"))
        if bind.scalar(sa.text("SELECT EXISTS (SELECT FROM external_app)")):
            raise RuntimeError("Cannot drop external_app while it still has rows.")
        op.drop_column("integration", "external_app_id")
        op.drop_column("gated_app", "external_app_id")
        op.drop_table("external_app__skill")
        op.drop_table("external_app_user_credential")
        op.drop_table("external_app")

    with_bounded_lock_wait(bind, drop_apps, "Drop the empty preset app tables")


def _timestamps() -> tuple[sa.Column, ...]:
    return tuple(
        sa.Column(
            name,
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        )
        for name in ("created_at", "updated_at")
    )


def downgrade() -> None:
    def restore_apps() -> None:
        op.create_table(
            "external_app",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("app_type", sa.String(), nullable=False, server_default="CUSTOM"),
            sa.Column(
                "upstream_url_patterns",
                postgresql.ARRAY(sa.String()),
                nullable=False,
                server_default="{}",
            ),
            sa.Column(
                "auth_template",
                postgresql.JSONB(),
                nullable=False,
                server_default=sa.text("'{}'::jsonb"),
            ),
            *_timestamps(),
            sa.Column("organization_credentials", sa.LargeBinary(), nullable=False),
            sa.Column("name", sa.String(), nullable=False),
            sa.Column(
                "enabled", sa.Boolean(), nullable=False, server_default=sa.true()
            ),
        )
        op.create_table(
            "external_app__skill",
            sa.Column(
                "external_app_id",
                sa.Integer(),
                sa.ForeignKey("external_app.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column(
                "skill_id",
                sa.Uuid(),
                sa.ForeignKey("skill.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.UniqueConstraint("skill_id", name="uq_external_app__skill_skill_id"),
        )
        op.create_table(
            "external_app_user_credential",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "external_app_id",
                sa.Integer(),
                sa.ForeignKey("external_app.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "user_id",
                sa.Uuid(),
                sa.ForeignKey("user.id", ondelete="CASCADE"),
                nullable=False,
            ),
            *_timestamps(),
            sa.Column("user_credentials", sa.LargeBinary(), nullable=False),
            sa.Column("granted_scopes", postgresql.ARRAY(sa.String()), nullable=True),
            sa.UniqueConstraint(
                "external_app_id",
                "user_id",
                name="uq_external_app_user_credential_app_user",
            ),
        )
        op.create_index(
            "ix_external_app_user_credential_user_id",
            "external_app_user_credential",
            ["user_id"],
        )
        for table, constraint in (
            ("integration", "integration_external_app_id_key"),
            ("gated_app", "uq_gated_app_external_app"),
        ):
            op.add_column(
                table, sa.Column("external_app_id", sa.Integer(), nullable=True)
            )
            op.create_unique_constraint(constraint, table, ["external_app_id"])
            op.create_foreign_key(
                f"{table}_external_app_id_fkey",
                table,
                "external_app",
                ["external_app_id"],
                ["id"],
                ondelete="CASCADE",
            )
        op.create_check_constraint(
            "ck_gated_app_single_target",
            "gated_app",
            "num_nonnulls(external_app_id, mcp_server_id) = 1",
        )

    with_bounded_lock_wait(
        op.get_bind(), restore_apps, "Restore the empty preset app tables"
    )
