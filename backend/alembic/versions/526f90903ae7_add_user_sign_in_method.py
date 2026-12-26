"""add user_sign_in_method

One row for each way that a user signed in: a password that the user knows,
an SSO provider (also SAML, which has no oauth_account row), an emailed link
or a JWT. The sign-in paths write the rows. The rules that keep users able to
sign in read them, and an admin can list a user's methods and take one away.

The backfill writes what the data shows:

- An SSO row for each oauth_account row. It points at the provider row with
  that name. A link with no provider row (the Google login from environment
  credentials) keeps its oauth name.
- A PASSWORD row for each standard account with no oauth_account row, which
  is what the code assumed before this table. This set also holds accounts
  that SAML, an emailed link or a JWT created with a random password: no data
  tells them apart from an account whose owner chose a password, so they get
  the row and keep the answer they had before. An account with a provider
  link gets none, because nothing records if its owner also knows a
  password: the next password sign-in or password change adds the row.
- No SSO, EMAIL_LINK or JWT row for a SAML, emailed-link or JWT sign-in,
  which left no record. The next sign-in adds the row.

Old API pods that run during the upgrade write no rows. The next sign-in of
such a user adds them.

Revision ID: 526f90903ae7
Revises: bcace6e80f4e
Create Date: 2026-12-23 16:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "526f90903ae7"
down_revision = "bcace6e80f4e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The foreign keys take locks on "user" and "sso_provider", so the wait
    # for them is bounded.
    def create_table() -> None:
        op.create_table(
            "user_sign_in_method",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "user_id",
                sa.UUID(),
                sa.ForeignKey("user.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("kind", sa.String(), nullable=False),
            sa.Column(
                "sso_provider_id",
                sa.Integer(),
                sa.ForeignKey("sso_provider.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column("legacy_oauth_name", sa.String(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "last_used_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        )

        op.create_index(  # migration-design: allow blocking-index - the table is new and empty, and nothing writes to it before this migration ends
            "uq_user_sign_in_method_kind",
            "user_sign_in_method",
            ["user_id", "kind"],
            unique=True,
            postgresql_where=sa.text(
                "sso_provider_id IS NULL AND legacy_oauth_name IS NULL"
            ),
        )
        op.create_index(  # migration-design: allow blocking-index - the table is new and empty, and nothing writes to it before this migration ends
            "uq_user_sign_in_method_provider",
            "user_sign_in_method",
            ["user_id", "sso_provider_id"],
            unique=True,
            postgresql_where=sa.text("sso_provider_id IS NOT NULL"),
        )
        op.create_index(  # migration-design: allow blocking-index - the table is new and empty, and nothing writes to it before this migration ends
            "uq_user_sign_in_method_legacy_oauth",
            "user_sign_in_method",
            ["user_id", "legacy_oauth_name"],
            unique=True,
            postgresql_where=sa.text("legacy_oauth_name IS NOT NULL"),
        )

    with_bounded_lock_wait(op.get_bind(), create_table, "Creating user_sign_in_method")
    op.execute(
        sa.text("""
            INSERT INTO user_sign_in_method (user_id, kind, sso_provider_id)
            SELECT DISTINCT link.user_id, 'SSO', provider.id
            FROM oauth_account AS link
            JOIN sso_provider AS provider ON provider.name = link.oauth_name
            """)
    )
    op.execute(
        sa.text("""
            INSERT INTO user_sign_in_method (user_id, kind, legacy_oauth_name)
            SELECT DISTINCT link.user_id, 'SSO', link.oauth_name
            FROM oauth_account AS link
            WHERE NOT EXISTS (
                SELECT 1 FROM sso_provider AS provider
                WHERE provider.name = link.oauth_name
            )
            """)
    )
    op.execute(
        sa.text("""
            INSERT INTO user_sign_in_method (user_id, kind)
            SELECT id, 'PASSWORD'
            FROM "user"
            WHERE account_type = 'STANDARD'
              AND id NOT IN (SELECT user_id FROM oauth_account)
            """)
    )


def downgrade() -> None:
    op.drop_table("user_sign_in_method")
