"""link oauth_account to its sign-in method

A user_sign_in_method row says that a user signs in through a provider. An
oauth_account row holds the provider's identity and tokens for that sign-in.
This revision points each oauth_account row at its sign-in method row, so the
method row is the one statement of the link and the database removes the
tokens with it: a provider delete removes its method rows, and each method
row removes its oauth_account rows.

oauth_name and user_id stay. The auth library finds a link by them.

The column is nullable. An API pod of the release before this one writes
oauth_account rows without it during the upgrade, and the next sign-in sets
it. Each existing row gets its method row here: revision 526f90903ae7 wrote
one for each (user_id, oauth_name).

oauth_account has at most one row for each user and provider. A sign-in and a
token refresh write it, and each of the two statements below holds its lock
for milliseconds on a table of that size.

Revision ID: 6df789784adb
Revises: 526f90903ae7
Create Date: 2026-12-24 20:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "6df789784adb"
down_revision = "526f90903ae7"
branch_labels = None
depends_on = None

_FK = "fk_oauth_account_sign_in_method"
_INDEX = "ix_oauth_account_sign_in_method_id"


def upgrade() -> None:
    def link() -> None:
        op.add_column(
            "oauth_account",
            sa.Column("sign_in_method_id", sa.Integer(), nullable=True),
        )
        op.execute(
            sa.text("""
                UPDATE oauth_account AS link
                SET sign_in_method_id = method.id
                FROM user_sign_in_method AS method
                LEFT JOIN sso_provider AS provider
                    ON provider.id = method.sso_provider_id
                WHERE method.user_id = link.user_id
                  AND method.kind = 'SSO'
                  AND link.oauth_name
                      = COALESCE(provider.name, method.legacy_oauth_name)
                """)
        )
        op.create_index(  # migration-design: allow blocking-index - oauth_account has at most one row for each user and provider, written by a sign-in and a token refresh
            _INDEX, "oauth_account", ["sign_in_method_id"]
        )
        op.create_foreign_key(  # migration-design: allow not-valid - oauth_account has at most one row for each user and provider; the check reads its rows in this transaction
            _FK,
            "oauth_account",
            "user_sign_in_method",
            ["sign_in_method_id"],
            ["id"],
            ondelete="CASCADE",
        )

    with_bounded_lock_wait(
        op.get_bind(), link, "Linking oauth_account to user_sign_in_method"
    )


def downgrade() -> None:
    def unlink() -> None:
        op.drop_constraint(_FK, "oauth_account", type_="foreignkey")
        op.drop_index(_INDEX, table_name="oauth_account")
        op.drop_column("oauth_account", "sign_in_method_id")

    with_bounded_lock_wait(
        op.get_bind(), unlink, "Unlinking oauth_account from user_sign_in_method"
    )
