"""add the client_credentials integration auth method

Revision ID: 27da1e1a6243
Revises: d50e6cd658ac
Create Date: 2026-11-30 12:00:00.000000

"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "27da1e1a6243"
down_revision = "d50e6cd658ac"
branch_labels = None
depends_on = None

CONSTRAINT = "ck_integration_auth_method"
LOCK_TIMEOUT = "60s"


def _replace_constraint(methods: tuple[str, ...]) -> None:
    op.drop_constraint(CONSTRAINT, "integration", type_="check")
    allowed = ", ".join(f"'{method}'" for method in methods)
    op.create_check_constraint(
        CONSTRAINT,
        "integration",
        f"auth_method IN ({allowed})",
        postgresql_not_valid=True,
    )


def _validate() -> None:
    bind = op.get_bind()
    schema: str = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    # Validate after the ALTER TABLE lock is released. env.py owns the
    # transaction, so Alembic's autocommit_block cannot be used.
    bind.commit()
    with bind.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
        try:
            quoted_schema = conn.dialect.identifier_preparer.quote_identifier(schema)
            conn.exec_driver_sql(
                f"ALTER TABLE {quoted_schema}.integration VALIDATE CONSTRAINT "
                f"{CONSTRAINT}"
            )
        finally:
            conn.exec_driver_sql("RESET lock_timeout")


def upgrade() -> None:
    _replace_constraint(
        ("oauth2", "api_key", "onyx_login", "managed", "client_credentials")
    )
    _validate()


def downgrade() -> None:
    # The old code knows these integrations only as OAuth sign-ins; their
    # organization token stays until it expires.
    op.execute(
        "UPDATE integration SET auth_method = 'oauth2' "
        "WHERE auth_method = 'client_credentials'"
    )
    _replace_constraint(("oauth2", "api_key", "onyx_login", "managed"))
    _validate()
