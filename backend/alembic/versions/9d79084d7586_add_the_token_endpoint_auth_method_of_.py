"""add the token endpoint auth method of an OAuth client

An admin who enters an OAuth client can pick how it authenticates at the
token endpoint: HTTP Basic or the request body. NULL keeps the automatic
choice, from the methods that the authorization server lists.

integration_oauth_client holds one row per integration, and only admin
saves write it. The check reads its rows in this transaction, in
with_bounded_lock_wait, which keeps each lock wait short and retries. The
migration runs once per tenant schema.

Revision ID: 9d79084d7586
Revises: 19193600e40c
Create Date: 2026-12-14 11:16:31.653991

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "9d79084d7586"
down_revision = "19193600e40c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    def add_column() -> None:
        op.add_column(
            "integration_oauth_client",
            sa.Column("token_endpoint_auth_method", sa.String(), nullable=True),
        )
        op.create_check_constraint(  # migration-design: allow not-valid - integration_oauth_client has one row per integration, written by admin saves
            "ck_integration_oauth_client_token_endpoint_auth_method",
            "integration_oauth_client",
            "token_endpoint_auth_method IN "
            "('client_secret_basic', 'client_secret_post')",
        )

    with_bounded_lock_wait(
        op.get_bind(),
        add_column,
        "Adding integration_oauth_client.token_endpoint_auth_method",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column(
            "integration_oauth_client", "token_endpoint_auth_method"
        ),
        "Dropping integration_oauth_client.token_endpoint_auth_method",
    )
