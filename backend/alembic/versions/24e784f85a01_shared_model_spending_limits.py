"""Add shared model spending limits.

Even large tenants typically have at most a few thousand admin-written limits.
A short index rebuild per tenant schema can briefly delay card edits and resets.
Downgrade drops shared budgets because the old schema cannot represent them.
"""

from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

revision = "24e784f85a01"
down_revision = "60e708be4c35"

_INDEX = """
CREATE UNIQUE INDEX uq_token_rate_limit_bucket ON token_rate_limit (
    scope, COALESCE(user_group_id, 0), {model_key},
    period, action, COALESCE(threshold_percent, 0)
) WHERE enabled
"""


def upgrade() -> None:
    def add_shared_models() -> None:
        op.execute(  # migration-design: allow not-valid - small table written by admins
            """
            ALTER TABLE token_rate_limit ADD COLUMN model_configuration_ids integer[]
            CONSTRAINT ck_token_rate_limit_shared_models CHECK (
                model_configuration_ids IS NULL OR
                (model_configuration_id IS NULL AND cardinality(model_configuration_ids) > 1)
            )
            """
        )
        op.drop_index("uq_token_rate_limit_bucket", table_name="token_rate_limit")
        key = "COALESCE(model_configuration_ids, ARRAY[COALESCE(model_configuration_id, 0)])"
        op.execute(
            _INDEX.format(model_key=key)
        )  # migration-design: allow blocking-index - small table written by admins

    with_bounded_lock_wait(op.get_bind(), add_shared_models, "add shared model budgets")


def downgrade() -> None:
    def remove_shared_models() -> None:
        op.execute(
            "DELETE FROM token_rate_limit WHERE model_configuration_ids IS NOT NULL"
        )
        op.drop_column("token_rate_limit", "model_configuration_ids")
        op.execute(
            _INDEX.format(model_key="COALESCE(model_configuration_id, 0)")
        )  # migration-design: allow blocking-index - small table written by admins

    with_bounded_lock_wait(
        op.get_bind(), remove_shared_models, "remove shared model budgets"
    )
