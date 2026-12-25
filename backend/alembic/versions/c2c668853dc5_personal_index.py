"""personal index

The data model of the personal index (per-user OAuth connectors). A template is
a connector with pairing_mode PER_USER on an integration. Each connected user
has one user pair (role USER, access type PERSONAL) on it, and the pair's
credential links the user's integration_connection row. A later stack adds a
content pair (role CONTENT) that holds an admin credential and grants no one.

Existing rows get pairing_mode SINGLE, role STANDARD and false for every new
flag, so nothing changes for them. No code reads the new columns yet.

Index questions: (1) connector, credential and connector_credential_pair hold
one row per connector or account, a few thousand on the largest deployment.
Templates add one pair and one credential per connected user later, but none
exist at this revision. The new tables are created empty. (2) Admins write
connector and credential rows. The indexing beat and workers update
connector_credential_pair rows (status, index times). A blocked write waits
for the build, which takes milliseconds on tables of this size, and
with_bounded_lock_wait limits the wait for the lock. (3) The migration runs
once per tenant schema, but the builds are plain, not concurrent, so no build
waits for the transactions of other schemas.

Revision ID: c2c668853dc5
Revises: bcace6e80f4e
Create Date: 2026-12-21 15:43:39.425275

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# Enum columns store the member names (native_enum=False), so the SQL below
# uses names such as 'PERSONAL'.

# revision identifiers, used by Alembic.
revision = "c2c668853dc5"
down_revision = "bcace6e80f4e"
branch_labels = None
depends_on = None

_LIVE_USER_PAIR = "role = 'USER' AND status <> 'DELETING'"
_LIVE_CONTENT_PAIR = "role = 'CONTENT' AND status <> 'DELETING'"


def _add_connector_columns() -> None:
    op.add_column(
        "connector",
        sa.Column(
            "pairing_mode",
            sa.String(),
            nullable=False,
            server_default="SINGLE",
        ),
    )
    op.add_column(  # migration-design: allow not-valid - connector holds one row per connector, a few thousand at most, written by admins; the new column is all NULL
        "connector",
        sa.Column(
            "integration_id",
            sa.Integer(),
            sa.ForeignKey("integration.id", ondelete="RESTRICT"),
            nullable=True,
        ),
    )
    op.add_column(
        "connector",
        sa.Column(
            "connect_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "connector",
        sa.Column(
            "connect_public",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "connector",
        sa.Column(
            "search_time_check",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column("connector", sa.Column("relist_freq", sa.Integer(), nullable=True))
    op.add_column(
        "connector",
        sa.Column("deleting_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Connector routes and the edit plan apply write connector rows without
    # knowing about templates, so the database keeps these rules.
    op.create_check_constraint(  # migration-design: allow not-valid - connector holds a few thousand admin-written rows at most; every row has the defaults
        "ck_connector_per_user_integration",
        "connector",
        "pairing_mode <> 'PER_USER' OR integration_id IS NOT NULL",
    )
    op.create_check_constraint(  # migration-design: allow not-valid - connector holds a few thousand admin-written rows at most; every row has the defaults
        "ck_connector_search_time_check_integration",
        "connector",
        "NOT search_time_check OR integration_id IS NOT NULL",
    )
    op.create_index(  # migration-design: allow blocking-index - connector holds a few thousand admin-written rows at most
        "ix_connector_integration_id",
        "connector",
        ["integration_id"],
        postgresql_where=sa.text("integration_id IS NOT NULL"),
    )


def _add_credential_column() -> None:
    op.add_column(  # migration-design: allow not-valid - credential holds one row per account, a few thousand at most, written by admins; the new column is all NULL
        "credential",
        sa.Column(
            "integration_connection_id",
            sa.Integer(),
            sa.ForeignKey("integration_connection.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index(  # migration-design: allow blocking-index - credential holds a few thousand admin-written rows at most
        "ix_credential_integration_connection_id",
        "credential",
        ["integration_connection_id"],
        postgresql_where=sa.text("integration_connection_id IS NOT NULL"),
    )


def _add_cc_pair_columns() -> None:
    op.add_column(
        "connector_credential_pair",
        sa.Column(
            "role",
            sa.String(),
            nullable=False,
            server_default="STANDARD",
        ),
    )
    op.add_column(
        "connector_credential_pair",
        sa.Column(
            "hidden_from_chat",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    # The access filters read only access_type. A CHECK keeps a user or
    # content pair PERSONAL against any code path that edits the access type.
    op.create_check_constraint(  # migration-design: allow not-valid - connector_credential_pair holds a few thousand rows at most, written by admins and the indexing workers; every row has role STANDARD
        "ck_cc_pair_role_personal",
        "connector_credential_pair",
        "role = 'STANDARD' OR access_type = 'PERSONAL'",
    )
    # Two connect requests for the same user can race, so only these indexes
    # keep one live user pair per (template, user) and per credential.
    op.create_index(  # migration-design: allow blocking-index - connector_credential_pair holds a few thousand rows at most, written by admins and the indexing workers; no row has role USER yet
        "uq_cc_pair_user_per_connector",
        "connector_credential_pair",
        ["connector_id", "creator_id"],
        unique=True,
        postgresql_where=sa.text(_LIVE_USER_PAIR),
    )
    op.create_index(  # migration-design: allow blocking-index - connector_credential_pair holds a few thousand rows at most, written by admins and the indexing workers; no row has role USER yet
        "uq_cc_pair_user_credential",
        "connector_credential_pair",
        ["credential_id"],
        unique=True,
        postgresql_where=sa.text(_LIVE_USER_PAIR),
    )
    op.create_index(  # migration-design: allow blocking-index - connector_credential_pair holds a few thousand rows at most, written by admins and the indexing workers; no row has role CONTENT yet
        "uq_cc_pair_content_per_connector",
        "connector_credential_pair",
        ["connector_id"],
        unique=True,
        postgresql_where=sa.text(_LIVE_CONTENT_PAIR),
    )
    op.create_index(  # migration-design: allow blocking-index - connector_credential_pair holds a few thousand rows at most, written by admins and the indexing workers
        "ix_cc_pair_connector_role",
        "connector_credential_pair",
        ["connector_id", "role"],
    )


def _create_document_set_connector() -> None:
    op.create_table(
        "document_set__connector",
        sa.Column(
            "document_set_id",
            sa.Integer(),
            sa.ForeignKey("document_set.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "connector_id",
            sa.Integer(),
            sa.ForeignKey("connector.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("is_current", sa.Boolean(), nullable=False, primary_key=True),
    )


def _create_connector_connect_group() -> None:
    op.create_table(
        "connector__connect_group",
        sa.Column(
            "connector_id",
            sa.Integer(),
            sa.ForeignKey("connector.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_group_id",
            sa.Integer(),
            sa.ForeignKey("user_group.id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )
    op.create_index(
        "ix_connector__connect_group_user_group_id",
        "connector__connect_group",
        ["user_group_id"],
    )


def upgrade() -> None:
    bind = op.get_bind()
    with_bounded_lock_wait(
        bind, _add_connector_columns, "Adding personal index columns to connector"
    )
    with_bounded_lock_wait(
        bind, _add_credential_column, "Adding credential.integration_connection_id"
    )
    with_bounded_lock_wait(
        bind,
        _add_cc_pair_columns,
        "Adding personal index columns to connector_credential_pair",
    )
    with_bounded_lock_wait(
        bind, _create_document_set_connector, "Creating document_set__connector"
    )
    with_bounded_lock_wait(
        bind, _create_connector_connect_group, "Creating connector__connect_group"
    )


def _drop_tables() -> None:
    op.drop_index(
        "ix_connector__connect_group_user_group_id",
        table_name="connector__connect_group",
    )
    op.drop_table("connector__connect_group")
    op.drop_table("document_set__connector")


def _drop_cc_pair_columns() -> None:
    op.drop_index("ix_cc_pair_connector_role", table_name="connector_credential_pair")
    op.drop_index(
        "uq_cc_pair_content_per_connector", table_name="connector_credential_pair"
    )
    op.drop_index("uq_cc_pair_user_credential", table_name="connector_credential_pair")
    op.drop_index(
        "uq_cc_pair_user_per_connector", table_name="connector_credential_pair"
    )
    op.drop_constraint(
        "ck_cc_pair_role_personal", "connector_credential_pair", type_="check"
    )
    op.drop_column("connector_credential_pair", "hidden_from_chat")
    op.drop_column("connector_credential_pair", "role")


def _drop_credential_column() -> None:
    op.drop_index("ix_credential_integration_connection_id", table_name="credential")
    op.drop_column("credential", "integration_connection_id")


def _drop_connector_columns() -> None:
    op.drop_index("ix_connector_integration_id", table_name="connector")
    op.drop_constraint(
        "ck_connector_search_time_check_integration", "connector", type_="check"
    )
    op.drop_constraint("ck_connector_per_user_integration", "connector", type_="check")
    op.drop_column("connector", "deleting_at")
    op.drop_column("connector", "relist_freq")
    op.drop_column("connector", "search_time_check")
    op.drop_column("connector", "connect_public")
    op.drop_column("connector", "connect_enabled")
    op.drop_column("connector", "integration_id")
    op.drop_column("connector", "pairing_mode")


def downgrade() -> None:
    bind = op.get_bind()
    with_bounded_lock_wait(bind, _drop_tables, "Dropping personal index tables")
    with_bounded_lock_wait(
        bind,
        _drop_cc_pair_columns,
        "Dropping personal index columns of connector_credential_pair",
    )
    with_bounded_lock_wait(
        bind, _drop_credential_column, "Dropping credential.integration_connection_id"
    )
    with_bounded_lock_wait(
        bind,
        _drop_connector_columns,
        "Dropping personal index columns of connector",
    )
