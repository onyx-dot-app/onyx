"""Add shared model spending limits.

A limit names its models in a join table, so one budget can cover several
models. `all_models` marks a limit on every model; a limit that is not
`all_models` covers exactly the models in the join table.

Even large tenants typically have at most a few thousand admin-written limits.
A short index rebuild per tenant schema can briefly delay card edits and resets.
Downgrade drops shared budgets because the old schema cannot represent them.

A reset baseline can now have no user: usage with no user (system usage, and
the usage of a deleted user) counts toward the workspace pool, so a reset
stores its baseline too. A deleted user's baselines keep counting the same way.
Downgrade drops those baselines.
"""

from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

revision = "24e784f85a01"
down_revision = "4f5b64640f69"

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

_BASELINE = "token_rate_limit_usage_baseline"
_BASELINE_USER_FK = "token_rate_limit_usage_baseline_user_id_fkey"


def _baseline_user_fk(ondelete: str) -> None:
    op.drop_constraint(_BASELINE_USER_FK, _BASELINE, type_="foreignkey")
    op.create_foreign_key(  # migration-design: allow not-valid - token_rate_limit_usage_baseline holds a few rows per reset limit
        _BASELINE_USER_FK, _BASELINE, "user", ["user_id"], ["id"], ondelete=ondelete
    )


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

        op.drop_constraint(f"{_BASELINE}_pkey", _BASELINE, type_="primary")
        op.execute(f"ALTER TABLE {_BASELINE} ADD COLUMN id serial PRIMARY KEY")
        op.alter_column(_BASELINE, "user_id", nullable=True)
        _baseline_user_fk("SET NULL")
        op.create_index(  # migration-design: allow blocking-index - token_rate_limit_usage_baseline holds a few rows per reset limit
            "ix_token_rate_limit_usage_baseline_limit_user",
            _BASELINE,
            ["token_rate_limit_id", "user_id"],
        )

    with_bounded_lock_wait(op.get_bind(), link_models, "add shared model budgets")


def downgrade() -> None:
    def unlink_models() -> None:
        op.drop_index("ix_token_rate_limit_usage_baseline_limit_user", _BASELINE)
        op.execute(f"DELETE FROM {_BASELINE} WHERE user_id IS NULL")
        _baseline_user_fk("CASCADE")
        op.alter_column(_BASELINE, "user_id", nullable=False)
        op.drop_constraint(f"{_BASELINE}_pkey", _BASELINE, type_="primary")
        op.drop_column(_BASELINE, "id")
        op.create_primary_key(
            f"{_BASELINE}_pkey", _BASELINE, ["token_rate_limit_id", "user_id"]
        )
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
