"""add plugin review requests

plugin_review_request records each request to publish a plugin version: who
made it and when, and the admin's decision with an optional reason. It
replaces plugin.pending_version_id. Each pending version becomes a PENDING
row, requested by the plugin's author, who is the only member that can make
a request.

The foreign keys of the new table wait for open transactions on plugin,
plugin_version and user, and dropping the column locks plugin, so each change
runs with a bounded lock wait. The downgrade restores the column from the
PENDING rows and deletes the denial notifications, whose type the previous
release does not know.

Revision ID: ed3195b6435c
Revises: a3c5e7f9b1d2
Create Date: 2026-12-09 09:54:10.229278

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "ed3195b6435c"
down_revision = "a3c5e7f9b1d2"
branch_labels = None
depends_on = None


def _create_plugin_review_request() -> None:
    op.create_table(
        "plugin_review_request",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plugin_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING",
                "APPROVED",
                "DENIED",
                "SUPERSEDED",
                name="pluginreviewstatus",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("requested_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "requested_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.clock_timestamp(),
            nullable=False,
        ),
        sa.Column("decided_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["plugin_id"], ["plugin.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["version_id", "plugin_id"],
            ["plugin_version.id", "plugin_version.plugin_id"],
            ondelete="CASCADE",
            name="fk_plugin_review_request_version",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by_user_id"], ["user.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["decided_by_user_id"], ["user.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_plugin_review_request_pending",
        "plugin_review_request",
        ["plugin_id"],
        unique=True,
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.create_index(
        "ix_plugin_review_request_plugin_requested_at",
        "plugin_review_request",
        ["plugin_id", "requested_at"],
    )


def upgrade() -> None:
    bind = op.get_bind()
    with_bounded_lock_wait(
        bind, _create_plugin_review_request, "Creating plugin_review_request"
    )
    # Only a pointer to a version of the same plugin moves; nothing else
    # can be a valid pending request. Migration rows must be the same on
    # every schema, so a row takes the id of its plugin, which had at most
    # one pending version.
    bind.execute(
        sa.text(
            """
            INSERT INTO plugin_review_request
                (id, plugin_id, version_id, status, requested_by_user_id)
            SELECT plugin.id, plugin.id, plugin.pending_version_id,
                   'PENDING', plugin.author_user_id
            FROM plugin
            JOIN plugin_version
              ON plugin_version.id = plugin.pending_version_id
             AND plugin_version.plugin_id = plugin.id
            """
        )
    )
    with_bounded_lock_wait(
        bind,
        lambda: op.drop_column("plugin", "pending_version_id"),
        "Dropping plugin.pending_version_id",
    )


def downgrade() -> None:
    bind = op.get_bind()
    with_bounded_lock_wait(
        bind,
        lambda: op.add_column(
            "plugin",
            sa.Column(
                "pending_version_id", postgresql.UUID(as_uuid=True), nullable=True
            ),
        ),
        "Adding plugin.pending_version_id",
    )
    bind.execute(
        sa.text(
            """
            UPDATE plugin
            SET pending_version_id = plugin_review_request.version_id
            FROM plugin_review_request
            WHERE plugin_review_request.plugin_id = plugin.id
              AND plugin_review_request.status = 'PENDING'
            """
        )
    )
    bind.execute(
        sa.text("DELETE FROM notification WHERE notif_type = 'SKILL_REVIEW_DENIED'")
    )
    with_bounded_lock_wait(
        bind,
        lambda: op.drop_table("plugin_review_request"),
        "Dropping plugin_review_request",
    )
