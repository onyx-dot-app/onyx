"""delete the preset and URL-pattern apps

Apps are integrations from the Onyx catalog (``onyx/integrations/integration_catalog.json``).
This deletes each integration that has an ``external_app`` row: the preset
apps (built-in apps with hand-written action catalogs) and the URL-pattern
custom apps. Their connections, OAuth clients, actions, policies, grants,
choices and agent and task links go with them by cascade. A scheduled task
that used one gets a removal record, as a delete in the app gives. The
built-in skill rows of the preset apps go too. Then the tables and columns
that only these apps used go: ``external_app``, its two old tables, the
``external_app_id`` columns of ``integration`` and ``gated_app``, and the
``preset`` and ``external_app`` values of two check constraints.

A downgrade gives back the empty tables and columns, with their constraints.
It cannot give back the deleted apps.

The DDL runs in one bounded lock wait (``with_bounded_lock_wait``): the table
drops also drop their foreign keys to ``user`` and ``skill``, and the
column and constraint changes lock ``integration``, ``gated_app``,
``integration_oauth_client`` and ``integration_action``. The three check
constraints are added valid in the migration transaction:
(1) ``integration`` and ``integration_oauth_client`` hold tens to hundreds of
rows per tenant, ``integration_action`` the tools of those integrations,
thousands of rows at most. (2) Admins and tool syncs write them; a sync that
waits for the check does not show to a user. (3) The migration runs once per
tenant schema; each check takes a bounded lock wait.

Revision ID: a7c4e2f9b1d3
Revises: 5c1e7a9b3d20
Create Date: 2026-12-10 12:00:00.000000

"""

import logging

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "a7c4e2f9b1d3"
down_revision = "5c1e7a9b3d20"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

# The built-in skill of each preset app.
_PRESET_SKILL_IDS = [
    "slack",
    "linear",
    "google-calendar",
    "google-drive",
    "gmail",
    "github",
    "hubspot",
    "notion",
    "zendesk",
]

_KIND_ROW_CHECK = (
    "CASE WHEN kind = 'mcp' "
    "THEN num_nonnulls(tool_id, api_app_id) = 0 "
    "ELSE coalesce(tool_id, api_app_id) IS NOT NULL "
    "END"
)
_OLD_KIND_ROW_CHECK = (
    "CASE WHEN kind = 'mcp' "
    "THEN num_nonnulls(external_app_id, tool_id, api_app_id) = 0 "
    "ELSE num_nonnulls(external_app_id, coalesce(tool_id, api_app_id)) = 1 "
    "END"
)


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "INSERT INTO scheduled_task__removed_integration "
            "(scheduled_task_id, integration_name) "
            "SELECT task.id, integration.name "
            "FROM scheduled_task__integration link "
            "JOIN integration ON integration.id = link.integration_id "
            "JOIN scheduled_task task ON task.id = link.scheduled_task_id "
            "WHERE integration.external_app_id IS NOT NULL "
            "AND task.deleted IS FALSE"
        )
    )
    deleted = bind.execute(
        sa.text("DELETE FROM integration WHERE external_app_id IS NOT NULL")
    ).rowcount
    bind.execute(sa.text("DELETE FROM external_app"))
    bind.execute(
        sa.text("DELETE FROM skill WHERE built_in_skill_id = ANY(:ids)").bindparams(
            sa.bindparam("ids", type_=postgresql.ARRAY(sa.String()))
        ),
        {"ids": _PRESET_SKILL_IDS},
    )
    logger.info("Deleted %s preset and URL-pattern app integration(s)", deleted)

    def drop_external_apps() -> None:
        # The table drops also drop their foreign keys to user and skill.
        op.drop_table("external_app__skill")
        op.drop_table("external_app_user_credential")
        op.drop_constraint("ck_gated_app_single_target", "gated_app", type_="check")
        op.drop_constraint("uq_gated_app_external_app", "gated_app", type_="unique")
        op.drop_column("gated_app", "external_app_id")
        op.alter_column("gated_app", "mcp_server_id", nullable=False)
        op.drop_constraint("ck_integration_kind_row", "integration", type_="check")
        op.drop_column("integration", "external_app_id")
        op.create_check_constraint(  # migration-design: allow not-valid - integration holds tens to hundreds of rows per tenant; admins write it
            "ck_integration_kind_row", "integration", _KIND_ROW_CHECK
        )
        op.drop_table("external_app")
        op.drop_constraint(
            "ck_integration_oauth_client_provider_mode",
            "integration_oauth_client",
            type_="check",
        )
        op.create_check_constraint(  # migration-design: allow not-valid - one row per integration at most; admins write it
            "ck_integration_oauth_client_provider_mode",
            "integration_oauth_client",
            "provider_mode IN ('manual', 'discovery', 'onyx')",
        )
        op.drop_constraint(
            "ck_integration_action_source", "integration_action", type_="check"
        )
        op.create_check_constraint(  # migration-design: allow not-valid - the tools of the integrations, thousands of rows per tenant at most; tool syncs write it
            "ck_integration_action_source",
            "integration_action",
            "source IN ('mcp', 'openapi', 'graphql')",
        )

    with_bounded_lock_wait(
        bind, drop_external_apps, "Dropping the external app tables and columns"
    )


def downgrade() -> None:
    def give_back_external_apps() -> None:
        op.drop_constraint(
            "ck_integration_action_source", "integration_action", type_="check"
        )
        op.create_check_constraint(
            "ck_integration_action_source",
            "integration_action",
            "source IN ('mcp', 'openapi', 'external_app', 'graphql')",
        )
        op.drop_constraint(
            "ck_integration_oauth_client_provider_mode",
            "integration_oauth_client",
            type_="check",
        )
        op.create_check_constraint(
            "ck_integration_oauth_client_provider_mode",
            "integration_oauth_client",
            "provider_mode IN ('preset', 'manual', 'discovery', 'onyx')",
        )
        op.create_table(
            "external_app",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("app_type", sa.String(), nullable=False, server_default="CUSTOM"),
            sa.Column(
                "upstream_url_patterns",
                postgresql.ARRAY(sa.String()),
                nullable=False,
                server_default="{}",
            ),
            sa.Column(
                "auth_template",
                postgresql.JSONB(),
                nullable=False,
                server_default=sa.text("'{}'::jsonb"),
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column("organization_credentials", sa.LargeBinary(), nullable=False),
            sa.Column(
                "enabled", sa.Boolean(), nullable=False, server_default=sa.true()
            ),
            sa.Column("name", sa.String(), nullable=False),
        )
        op.drop_constraint("ck_integration_kind_row", "integration", type_="check")
        op.add_column(
            "integration",
            sa.Column(
                "external_app_id",
                sa.Integer(),
                sa.ForeignKey("external_app.id", ondelete="CASCADE"),
                nullable=True,
            ),
        )
        op.create_unique_constraint(
            "integration_external_app_id_key", "integration", ["external_app_id"]
        )
        op.create_check_constraint(
            "ck_integration_kind_row", "integration", _OLD_KIND_ROW_CHECK
        )
        op.alter_column("gated_app", "mcp_server_id", nullable=True)
        op.add_column(
            "gated_app",
            sa.Column(
                "external_app_id",
                sa.Integer(),
                sa.ForeignKey("external_app.id", ondelete="CASCADE"),
                nullable=True,
            ),
        )
        op.create_unique_constraint(
            "uq_gated_app_external_app", "gated_app", ["external_app_id"]
        )
        op.create_check_constraint(
            "ck_gated_app_single_target",
            "gated_app",
            "num_nonnulls(external_app_id, mcp_server_id) = 1",
        )
        op.create_table(
            "external_app_user_credential",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "external_app_id",
                sa.Integer(),
                sa.ForeignKey("external_app.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "user_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("user.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column("user_credentials", sa.LargeBinary(), nullable=False),
            sa.Column("granted_scopes", postgresql.ARRAY(sa.String()), nullable=True),
            sa.UniqueConstraint(
                "external_app_id",
                "user_id",
                name="uq_external_app_user_credential_app_user",
            ),
        )
        op.create_table(
            "external_app__skill",
            sa.Column(
                "external_app_id",
                sa.Integer(),
                sa.ForeignKey("external_app.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column(
                "skill_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("skill.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.UniqueConstraint("skill_id", name="uq_external_app__skill_skill_id"),
        )

    with_bounded_lock_wait(
        op.get_bind(),
        give_back_external_apps,
        "Giving back the external app tables and columns",
    )
