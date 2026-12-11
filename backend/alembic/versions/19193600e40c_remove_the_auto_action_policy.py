"""remove the auto action policy

Revision ID: 19193600e40c
Revises: 6ab506e3279f
Create Date: 2026-12-11 11:08:40.428319

Auto is no longer a saved action policy. It is an approval mode of a chat,
which sends each Ask to the Auto Approve Model. A saved Auto becomes Ask, so
a chat in the Auto mode still sends the action to the model and a chat in the
Manual mode asks.

The upgrade changes Auto to Ask in the admin and user policy rows, in the
default policy of each action, and in the action settings of each agent link
and each scheduled task link. The code no longer reads an Auto value, and it
blocks each action of a link whose settings do not parse.

These tables hold few rows per schema, and admin and user changes write them.
The upgrade runs in with_bounded_lock_wait, which keeps each lock wait short
and retries.

The downgrade does nothing: it cannot tell a converted Ask from a saved one.
"""

from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "19193600e40c"
down_revision = "6ab506e3279f"
branch_labels = None
depends_on = None

_LINK_TABLES = ("persona__integration", "scheduled_task__integration")


def upgrade() -> None:
    def auto_to_ask() -> None:
        op.execute(
            "UPDATE integration_action_policy SET policy = 'ask' WHERE policy = 'auto'"
        )
        op.execute(
            "UPDATE integration_action SET default_policy = 'ask' "
            "WHERE default_policy = 'auto'"
        )
        for table in _LINK_TABLES:
            op.execute(
                f"UPDATE {table} "
                "SET action_settings = jsonb_set(action_settings, '{default}', "
                "'\"ask\"') "
                "WHERE action_settings->>'default' = 'auto'"
            )
            op.execute(
                f"UPDATE {table} "
                "SET action_settings = jsonb_set(action_settings, '{actions}', "
                "(SELECT jsonb_object_agg(key, CASE WHEN value = '\"auto\"'::jsonb "
                "THEN '\"ask\"'::jsonb ELSE value END) "
                "FROM jsonb_each(action_settings->'actions'))) "
                "WHERE jsonb_typeof(action_settings->'actions') = 'object' "
                "AND EXISTS (SELECT 1 FROM jsonb_each_text("
                "action_settings->'actions') WHERE value = 'auto')"
            )

    with_bounded_lock_wait(op.get_bind(), auto_to_ask, "Changing Auto policies to Ask")


def downgrade() -> None:
    pass
