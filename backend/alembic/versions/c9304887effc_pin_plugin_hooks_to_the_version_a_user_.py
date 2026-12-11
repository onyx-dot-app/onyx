"""pin plugin hooks to the version a user turned on

A share recipient runs only the hooks of enabled_version_id. Rows that are on
get the version that the user runs today (the author and a share recipient run
the current version, other users the published one), so those hooks keep
running.

Revision ID: c9304887effc
Revises: a3c51e9d27f4
Create Date: 2026-12-10 11:22:10.668339

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "c9304887effc"
down_revision = "a3c51e9d27f4"
branch_labels = None
depends_on = None

FK_NAME = "fk_user_plugin_preference_enabled_version_id"


def _add_column() -> None:
    op.add_column(
        "user_plugin_preference",
        sa.Column("enabled_version_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        FK_NAME,
        "user_plugin_preference",
        "plugin_version",
        ["enabled_version_id"],
        ["id"],
        ondelete="SET NULL",
        postgresql_not_valid=True,
    )


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _add_column, "add user_plugin_preference.enabled_version_id"
    )
    # The foreign key checks each row that this update writes.
    op.execute(
        """
        UPDATE user_plugin_preference AS p
        SET enabled_version_id = CASE
            WHEN plugin.author_user_id = p.user_id
                OR EXISTS (
                    SELECT 1 FROM plugin__user AS share
                    WHERE share.plugin_id = plugin.id AND share.user_id = p.user_id
                )
                OR EXISTS (
                    SELECT 1 FROM plugin__user_group AS share
                    JOIN user__user_group AS member
                        ON member.user_group_id = share.user_group_id
                    WHERE share.plugin_id = plugin.id
                        AND member.user_id = p.user_id
                        AND share.permission IS NOT NULL
                )
            THEN plugin.current_version_id
            ELSE COALESCE(plugin.published_version_id, plugin.current_version_id)
        END
        FROM plugin
        WHERE plugin.id = p.plugin_id AND p.enabled
        """
    )


def _drop_column() -> None:
    op.drop_constraint(FK_NAME, "user_plugin_preference", type_="foreignkey")
    op.drop_column("user_plugin_preference", "enabled_version_id")


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _drop_column, "drop user_plugin_preference.enabled_version_id"
    )
