"""Add shared model spending limits.

A limit names its models in a join table, so one budget can cover several
models. `all_models` marks a limit on every model; a limit that is not
`all_models` covers exactly the models in the join table.

Even large tenants typically have at most a few thousand admin-written limits.
A short index rebuild per tenant schema can briefly delay card edits and resets.
Downgrade drops shared budgets because the old schema cannot represent them.
"""

from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

revision = "24e784f85a01"
down_revision = "60e708be4c35"

_OLD_INDEX = """
CREATE UNIQUE INDEX uq_token_rate_limit_bucket ON token_rate_limit (
    scope, COALESCE(user_group_id, 0), COALESCE(model_configuration_id, 0),
    period, action, COALESCE(threshold_percent, 0)
) WHERE enabled
"""

# Model sets are kept unique under the card lock; the index covers the rows
# that have no model set.
_NEW_INDEX = """
CREATE UNIQUE INDEX uq_token_rate_limit_bucket ON token_rate_limit (
    scope, COALESCE(user_group_id, 0), period, action, COALESCE(threshold_percent, 0)
) WHERE enabled AND all_models
"""


def upgrade() -> None:
    def link_models() -> None:
        op.execute(
            """
            CREATE TABLE token_rate_limit__model_configuration (
                token_rate_limit_id integer NOT NULL
                    REFERENCES token_rate_limit (id) ON DELETE CASCADE,
                model_configuration_id integer NOT NULL
                    REFERENCES model_configuration (id) ON DELETE CASCADE,
                PRIMARY KEY (token_rate_limit_id, model_configuration_id)
            )
            """
        )
        op.execute(
            "CREATE INDEX ix_token_rate_limit__model_configuration_model_configuration_id "
            "ON token_rate_limit__model_configuration (model_configuration_id)"
        )
        op.execute(
            "ALTER TABLE token_rate_limit "
            "ADD COLUMN all_models boolean NOT NULL DEFAULT true"
        )
        op.execute(
            """
            INSERT INTO token_rate_limit__model_configuration
                (token_rate_limit_id, model_configuration_id)
            SELECT id, model_configuration_id FROM token_rate_limit
            WHERE model_configuration_id IS NOT NULL
            """
        )
        op.execute(
            "UPDATE token_rate_limit SET all_models = false "
            "WHERE model_configuration_id IS NOT NULL"
        )
        op.drop_index("uq_token_rate_limit_bucket", table_name="token_rate_limit")
        op.drop_column("token_rate_limit", "model_configuration_id")
        op.execute(
            _NEW_INDEX
        )  # migration-design: allow blocking-index - small table written by admins

    with_bounded_lock_wait(op.get_bind(), link_models, "add shared model budgets")


def downgrade() -> None:
    def unlink_models() -> None:
        op.execute(
            """
            DELETE FROM token_rate_limit t
            WHERE NOT t.all_models AND (
                SELECT count(*) FROM token_rate_limit__model_configuration m
                WHERE m.token_rate_limit_id = t.id
            ) <> 1
            """
        )
        op.execute(
            "ALTER TABLE token_rate_limit ADD COLUMN model_configuration_id integer "
            "REFERENCES model_configuration (id) ON DELETE CASCADE"
        )
        op.execute(
            """
            UPDATE token_rate_limit t SET model_configuration_id = m.model_configuration_id
            FROM token_rate_limit__model_configuration m
            WHERE m.token_rate_limit_id = t.id
            """
        )
        op.drop_index("uq_token_rate_limit_bucket", table_name="token_rate_limit")
        op.drop_column("token_rate_limit", "all_models")
        op.execute("DROP TABLE token_rate_limit__model_configuration")
        op.execute(
            _OLD_INDEX
        )  # migration-design: allow blocking-index - small table written by admins

    with_bounded_lock_wait(op.get_bind(), unlink_models, "remove shared model budgets")
