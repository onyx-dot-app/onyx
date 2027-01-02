"""remove the auto action policy

Revision ID: 19193600e40c
Revises: dc7260857abe
Create Date: 2026-12-11 11:08:40.428319

Auto is no longer a saved action policy. It is an approval mode of a chat,
which sends each Ask to the Auto Approve Model. A saved Auto becomes Ask, so
a chat in the Auto mode still sends the action to the model and a chat in the
Manual mode asks.

The upgrade changes Auto to Ask in the admin and user policy rows, in the
default policy of each action, and in the default and action rows of each
agent link and each scheduled task link. The links' action_settings JSON is
unused since 5d1e8c3a9f72, so it stays as it is.

These tables hold few rows per schema, and admin and user changes write them.
The upgrade runs in with_bounded_lock_wait, which keeps each lock wait short
and retries.

The downgrade does nothing: it cannot tell a converted Ask from a saved one.
"""

from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "19193600e40c"
down_revision = "dc7260857abe"
branch_labels = None
depends_on = None

# Each link table and its action rows (5d1e8c3a9f72).
_LINK_TABLES = (
    ("persona__integration", "persona__integration_action"),
    ("scheduled_task__integration", "scheduled_task__integration_action"),
)


def upgrade() -> None:
    def auto_to_ask() -> None:
        op.execute(
            "UPDATE integration_action_policy SET policy = 'ask' WHERE policy = 'auto'"
        )
        op.execute(
            "UPDATE integration_action SET default_policy = 'ask' "
            "WHERE default_policy = 'auto'"
        )
        for link, actions in _LINK_TABLES:
            op.execute(
                f"UPDATE {link} SET default_policy = 'ask' "
                "WHERE default_policy = 'auto'"
            )
            op.execute(f"UPDATE {actions} SET policy = 'ask' WHERE policy = 'auto'")

    with_bounded_lock_wait(op.get_bind(), auto_to_ask, "Changing Auto policies to Ask")


def downgrade() -> None:
    pass
