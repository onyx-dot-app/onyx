"""delete the preset and URL-pattern apps

Apps are integrations from the Onyx catalog (``onyx/integrations/integration_catalog.json``).
This deletes each integration that has an ``external_app`` row: the preset
apps (built-in apps with hand-written action catalogs) and the URL-pattern
custom apps. Their connections, OAuth clients, actions, policies, grants,
choices and agent and task links go with them by cascade. A scheduled task
that used one gets a removal record, as a delete in the app gives. The
built-in skill rows of the preset apps go too, and so do the ``external_app``
rows and their ``gated_app`` rows. Approval requests in chats stay: they let
go of the gated app first.

The ``external_app`` tables and the ``external_app_id`` columns of
``integration`` and ``gated_app`` stay, empty and unused. The code reads
and writes none of them (``alembic/env.py`` lists them as kept without a
model). The migration also removes the ``preset`` value of the OAuth provider
mode check, takes ``external_app_id`` out of the integration kind check, and
makes ``gated_app.mcp_server_id`` NOT NULL. The other-request action keeps
its ``external_app`` action source.

A downgrade gives back the old checks and the nullable column. It cannot give
back the deleted apps.

The DDL runs in one bounded lock wait (``with_bounded_lock_wait``): the
constraint and column changes lock ``integration``, ``gated_app`` and
``integration_oauth_client``. The two check constraints are added valid in
the migration transaction: (1) ``integration`` and ``integration_oauth_client``
hold tens to hundreds of rows per tenant. (2) Admins and tool syncs write them; a sync that
waits for the check does not show to a user. (3) The migration runs once per
tenant schema; each check takes a bounded lock wait.

Revision ID: a7c4e2f9b1d3
Revises: e0b16b4fe0cf
Create Date: 2026-12-10 12:00:00.000000

"""

import logging

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "a7c4e2f9b1d3"
down_revision = "e0b16b4fe0cf"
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
    # A chat keeps its approval cards: the delete of a gated app would cascade
    # to them, so they let go of it first, as they do of a deleted integration.
    bind.execute(
        sa.text(
            "UPDATE approval_request SET gated_app_id = NULL "
            "WHERE gated_app_id IN "
            "(SELECT id FROM gated_app WHERE external_app_id IS NOT NULL)"
        )
    )
    bind.execute(sa.text("DELETE FROM external_app"))
    bind.execute(
        sa.text("DELETE FROM skill WHERE built_in_skill_id = ANY(:ids)").bindparams(
            sa.bindparam("ids", type_=postgresql.ARRAY(sa.String()))
        ),
        {"ids": _PRESET_SKILL_IDS},
    )
    logger.info("Deleted %s preset and URL-pattern app integration(s)", deleted)

    def change_checks() -> None:
        op.alter_column("gated_app", "mcp_server_id", nullable=False)
        op.drop_constraint("ck_integration_kind_row", "integration", type_="check")
        op.create_check_constraint(  # migration-design: allow not-valid - integration holds tens to hundreds of rows per tenant; admins write it
            "ck_integration_kind_row", "integration", _KIND_ROW_CHECK
        )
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

    with_bounded_lock_wait(
        bind, change_checks, "Changing the integration and gated app checks"
    )


def downgrade() -> None:
    def give_back_checks() -> None:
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
        op.drop_constraint("ck_integration_kind_row", "integration", type_="check")
        op.create_check_constraint(
            "ck_integration_kind_row", "integration", _OLD_KIND_ROW_CHECK
        )
        op.alter_column("gated_app", "mcp_server_id", nullable=True)

    with_bounded_lock_wait(
        op.get_bind(),
        give_back_checks,
        "Giving back the integration and gated app checks",
    )
