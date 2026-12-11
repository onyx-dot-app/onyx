"""Many MCP servers per integration

Revision ID: e0b16b4fe0cf
Revises: 6ab506e3279f
Create Date: 2026-12-09 12:00:00.000000

An MCP integration holds one or more mcp_server rows, one for each MCP
endpoint. The rows share the sign-in of the integration. The link moves from
integration.mcp_server_id to mcp_server.integration_id. An integration that
an admin sets up from the Onyx catalog has one row for each product:
integration.catalog_key names the catalog entry, mcp_server.product_key names
the product, and mcp_server.enabled turns the product on or off. Many
integrations can come from one catalog entry. Each action of an MCP
integration records the server of its tool in integration_action.mcp_server_id.

The upgrade fills mcp_server.integration_id from integration.mcp_server_id,
and integration_action.mcp_server_id from that link. An mcp_server row with no
integration cannot be reached, so the upgrade deletes it. No code writes
mcp_server__user_group: an integration holds its own access. Its rows have no
cascade and would block the delete of an integration, so the upgrade deletes
them.

An integration has no Default install setting: a member turns an Available
integration on. So that members keep the integrations that they have on, the
upgrade saves an on choice for each active standard user (not a bot, a
service account, an anonymous user or an account of permission sync) whose
setting of an integration is Default and who has no choice saved, then turns
each Default setting of an integration, and of its groups, into Available. The
downgrade keeps them Available. The insert writes at most one row for each such
user and each integration with a Default setting: about 200,000 rows for
10,000 users and 20 such integrations, and none where no setting is Default.

Integrations have no shares that members make: an action manager gives an
integration to the company, to groups or to users, and the creator gets no
access from being the creator. So that nobody loses access, each integration
with an owner gives its owner an explicit grant (one row for each such
integration), the user shares stay as grants, and a group
share of an Off integration becomes an Available group setting. A group share
of another integration goes, so that its members keep the company setting, as
before. The share column of the group rows goes.

The choices and the settings change first, before the DDL takes its exclusive
locks, so the insert holds only row locks while it runs. They stay in the
schema's migration transaction: a step after its commit would leave a schema
whose upgrade cannot run again when that step fails.

The whole upgrade runs in with_bounded_lock_wait in the schema's migration
transaction. mcp_server, integration and integration_action hold a few rows
for each MCP server and tool of a tenant. Admin changes and tool syncs write
them, and chat turns read them. The foreign keys are added valid and the
indexes are built plainly, because each check and build reads only these small
tables. Readers and writers of the three tables wait until the schema's
migration transaction commits.
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "e0b16b4fe0cf"
down_revision = "6ab506e3279f"
branch_labels = None
depends_on = None

_SERVER_INTEGRATION_FK = "fk_mcp_server_integration"
_SERVER_INTEGRATION_INDEX = "ix_mcp_server_integration_id"
_SERVER_PRODUCT_UNIQUE = "uq_mcp_server_integration_product"
_ACTION_SERVER_FK = "fk_integration_action_mcp_server"
_ACTION_SERVER_INDEX = "ix_integration_action_mcp_server_id"
_KIND_ROW_CHECK = "ck_integration_kind_row"
_SINGLE_KIND_ROW_CHECK = "ck_integration_single_kind_row"
# An MCP integration has no API kind row, and an API integration has exactly
# one. Old code writes the kind rows during a deploy.
_KIND_ROW_RULE = (
    "CASE WHEN kind = 'mcp' "
    "THEN num_nonnulls(external_app_id, tool_id, api_app_id) = 0 "
    "ELSE num_nonnulls(external_app_id, coalesce(tool_id, api_app_id)) = 1 END"
)

_RANK = (
    "CASE {} WHEN 'REQUIRED' THEN 3 WHEN 'DEFAULT' THEN 2 "
    "WHEN 'AVAILABLE' THEN 1 WHEN 'NOT_AVAILABLE' THEN 0 END"
)
# The install setting rule of onyx.db.plugin_access: a user in no non-default
# group gets the company setting; a user with a non-default group that gives
# no setting gets the most open of the company and group settings; else the
# most open group setting. Rank 2 is Default. The owner and the shares get at
# least Available, which does not change a Default.
_SAVE_DEFAULT_CHOICES = f"""
WITH candidate AS (
    SELECT id, {_RANK.format("installation_policy")} AS company_rank
    FROM integration
    WHERE installation_policy = 'DEFAULT'
       OR id IN (
           SELECT integration_id FROM integration__user_group
           WHERE installation_policy = 'DEFAULT'
       )
),
user_groups AS (
    SELECT ug.user_id, count(*) AS groups
    FROM user__user_group ug
    JOIN user_group g ON g.id = ug.user_group_id
    WHERE NOT g.is_default
    GROUP BY ug.user_id
),
group_rows AS (
    SELECT ug.user_id, r.integration_id,
        max({_RANK.format("r.installation_policy")})
            FILTER (WHERE NOT g.is_default) AS max_rank,
        count(r.installation_policy) FILTER (WHERE NOT g.is_default)
            AS setting_groups
    FROM integration__user_group r
    JOIN user__user_group ug ON ug.user_group_id = r.user_group_id
    JOIN user_group g ON g.id = ug.user_group_id
    WHERE r.integration_id IN (SELECT id FROM candidate)
    GROUP BY ug.user_id, r.integration_id
)
INSERT INTO user_integration_preference (user_id, integration_id, enabled)
SELECT u.id, c.id, true
FROM "user" u
CROSS JOIN candidate c
LEFT JOIN user_groups ugc ON ugc.user_id = u.id
LEFT JOIN group_rows gr ON gr.user_id = u.id AND gr.integration_id = c.id
WHERE u.is_active
AND u.account_type = 'STANDARD'
AND CASE
    WHEN coalesce(ugc.groups, 0) = 0 THEN c.company_rank
    WHEN coalesce(gr.setting_groups, 0) < ugc.groups
        THEN greatest(gr.max_rank, c.company_rank)
    ELSE gr.max_rank
END = 2
ON CONFLICT (user_id, integration_id) DO NOTHING
"""


def upgrade() -> None:
    def move_link() -> None:
        op.execute(
            "INSERT INTO integration__user (integration_id, user_id) "
            "SELECT id, owner_user_id FROM integration "
            "WHERE owner_user_id IS NOT NULL ON CONFLICT DO NOTHING"
        )
        # Before the group shares become settings, which the rule of
        # _SAVE_DEFAULT_CHOICES would count.
        op.execute(_SAVE_DEFAULT_CHOICES)
        op.execute(
            "UPDATE integration SET installation_policy = 'AVAILABLE' "
            "WHERE installation_policy = 'DEFAULT'"
        )
        op.execute(
            "UPDATE integration__user_group SET installation_policy = 'AVAILABLE' "
            "WHERE installation_policy = 'DEFAULT'"
        )
        # A group share with no setting gave its members the company
        # setting, at least Available. With the company setting Off, the
        # share becomes Available; else the row goes, so that the members
        # keep the company setting, such as Required.
        op.execute(
            "UPDATE integration__user_group SET installation_policy = 'AVAILABLE' "
            "WHERE permission IS NOT NULL AND installation_policy IS NULL "
            "AND integration_id IN (SELECT id FROM integration "
            "WHERE installation_policy = 'NOT_AVAILABLE')"
        )
        op.execute(
            "DELETE FROM integration__user_group WHERE installation_policy IS NULL"
        )
        op.add_column("mcp_server", sa.Column("integration_id", sa.Integer()))
        op.add_column(
            "mcp_server",
            sa.Column(
                "enabled", sa.Boolean(), nullable=False, server_default=sa.true()
            ),
        )
        op.add_column("mcp_server", sa.Column("product_key", sa.String()))
        op.add_column("integration", sa.Column("catalog_key", sa.String()))
        op.execute(
            "UPDATE mcp_server SET integration_id = integration.id "
            "FROM integration WHERE integration.mcp_server_id = mcp_server.id"
        )
        # The other tables that point at mcp_server lose their rows by cascade.
        op.execute("DELETE FROM mcp_server__user_group")
        op.execute("DELETE FROM mcp_server WHERE integration_id IS NULL")
        op.alter_column("mcp_server", "integration_id", nullable=False)
        op.create_foreign_key(  # migration-design: allow not-valid - mcp_server and integration hold a few admin-written rows per tenant; the check reads their rows in this transaction
            _SERVER_INTEGRATION_FK,
            "mcp_server",
            "integration",
            ["integration_id"],
            ["id"],
            ondelete="CASCADE",
        )
        op.create_index(  # migration-design: allow blocking-index - mcp_server holds a few admin-written rows per tenant; the lock lasts until this schema's migration commits
            _SERVER_INTEGRATION_INDEX, "mcp_server", ["integration_id"]
        )
        op.create_index(  # migration-design: allow blocking-index - mcp_server holds a few admin-written rows per tenant; the lock lasts until this schema's migration commits
            _SERVER_PRODUCT_UNIQUE,
            "mcp_server",
            ["integration_id", "product_key"],
            unique=True,
        )

        op.add_column("integration_action", sa.Column("mcp_server_id", sa.Integer()))
        op.execute(
            "UPDATE integration_action SET mcp_server_id = mcp_server.id "
            "FROM mcp_server "
            "WHERE mcp_server.integration_id = integration_action.integration_id"
        )
        op.create_foreign_key(  # migration-design: allow not-valid - integration_action holds the tools of a tenant's integrations and is written by admin tool syncs; the check reads its rows in this transaction
            _ACTION_SERVER_FK,
            "integration_action",
            "mcp_server",
            ["mcp_server_id"],
            ["id"],
            ondelete="CASCADE",
        )
        op.create_index(  # migration-design: allow blocking-index - integration_action holds the tools of a tenant's integrations and is written by admin tool syncs; the lock lasts until this schema's migration commits
            _ACTION_SERVER_INDEX, "integration_action", ["mcp_server_id"]
        )

        op.drop_constraint(_SINGLE_KIND_ROW_CHECK, "integration", type_="check")
        op.drop_constraint(_KIND_ROW_CHECK, "integration", type_="check")
        op.drop_column("integration", "mcp_server_id")
        op.drop_column("integration__user_group", "permission")
        op.alter_column(
            "integration__user_group", "installation_policy", nullable=False
        )
        op.create_check_constraint(  # migration-design: allow not-valid - integration holds a few admin-written rows per tenant; the check reads its rows in this transaction
            _KIND_ROW_CHECK, "integration", _KIND_ROW_RULE
        )

    with_bounded_lock_wait(
        op.get_bind(), move_link, "Moving the MCP server link to mcp_server"
    )


def downgrade() -> None:
    def restore_link() -> None:
        op.alter_column("integration__user_group", "installation_policy", nullable=True)
        op.add_column("integration__user_group", sa.Column("permission", sa.String()))
        op.drop_constraint(_KIND_ROW_CHECK, "integration", type_="check")
        op.add_column("integration", sa.Column("mcp_server_id", sa.Integer()))
        # The previous release holds one server for each integration: the
        # oldest server that is on stays, else the oldest one, and the others
        # go with their actions. An integration whose kept server is off
        # becomes Not available, because the previous release has no off
        # server.
        op.execute(
            "DELETE FROM mcp_server s WHERE EXISTS (SELECT 1 FROM mcp_server f "
            "WHERE f.integration_id = s.integration_id AND ((f.enabled AND NOT "
            "s.enabled) OR (f.enabled = s.enabled AND f.id < s.id)))"
        )
        op.execute(
            "UPDATE integration SET installation_policy = 'NOT_AVAILABLE' "
            "FROM mcp_server "
            "WHERE mcp_server.integration_id = integration.id "
            "AND NOT mcp_server.enabled"
        )
        op.execute(
            "UPDATE integration SET mcp_server_id = mcp_server.id FROM mcp_server "
            "WHERE mcp_server.integration_id = integration.id"
        )
        # The previous release names an action by the tool name alone. The
        # action keys of the kept server lose their product prefix, and so do
        # the policies, agent and task settings and approvals that name them.
        # Keys of the products that went name no action of the previous
        # release, so their policies and settings go too.
        op.execute(
            "UPDATE integration_action a "
            "SET key = substr(a.key, length(s.product_key) + 3) "
            "FROM mcp_server s WHERE s.integration_id = a.integration_id "
            "AND s.product_key IS NOT NULL "
            "AND left(a.key, length(s.product_key) + 2) = s.product_key || '__'"
        )
        op.execute(
            "DELETE FROM integration_action_policy p USING mcp_server s "
            "WHERE s.integration_id = p.integration_id "
            "AND s.product_key IS NOT NULL AND p.action <> '' "
            "AND left(p.action, length(s.product_key) + 2) <> s.product_key || '__'"
        )
        op.execute(
            "UPDATE integration_action_policy p "
            "SET action = substr(p.action, length(s.product_key) + 3) "
            "FROM mcp_server s WHERE s.integration_id = p.integration_id "
            "AND s.product_key IS NOT NULL AND p.action <> ''"
        )
        op.execute(
            "UPDATE approval_request r "
            "SET action_id = substr(r.action_id, length(s.product_key) + 3) "
            "FROM mcp_server s WHERE s.integration_id = r.integration_id "
            "AND s.product_key IS NOT NULL "
            "AND left(r.action_id, length(s.product_key) + 2) = s.product_key || '__'"
        )
        for link in ("persona__integration", "scheduled_task__integration"):
            op.execute(
                f"UPDATE {link} l SET action_settings = jsonb_set("
                "l.action_settings, '{actions}', coalesce(("
                "SELECT jsonb_object_agg(substr(e.key, length(s.product_key) + 3), "
                "e.value) FROM jsonb_each(l.action_settings -> 'actions') e "
                "WHERE left(e.key, length(s.product_key) + 2) = "
                "s.product_key || '__'), '{}'::jsonb)) "
                "FROM mcp_server s WHERE s.integration_id = l.integration_id "
                "AND s.product_key IS NOT NULL "
                "AND jsonb_typeof(l.action_settings -> 'actions') = 'object'"
            )
        # A catalog integration with no product turned on yet has no server,
        # which the previous release cannot hold.
        op.execute(
            "DELETE FROM integration WHERE kind = 'mcp' AND mcp_server_id IS NULL"
        )
        op.create_foreign_key(
            "integration_mcp_server_id_fkey",
            "integration",
            "mcp_server",
            ["mcp_server_id"],
            ["id"],
            ondelete="CASCADE",
        )
        op.create_unique_constraint(
            "integration_mcp_server_id_key", "integration", ["mcp_server_id"]
        )
        op.create_check_constraint(
            _SINGLE_KIND_ROW_CHECK,
            "integration",
            "num_nonnulls(mcp_server_id, external_app_id, "
            "coalesce(tool_id, api_app_id)) = 1",
        )
        op.create_check_constraint(
            _KIND_ROW_CHECK,
            "integration",
            "(kind = 'mcp') = (mcp_server_id IS NOT NULL)",
        )
        op.drop_index(_ACTION_SERVER_INDEX, table_name="integration_action")
        op.drop_constraint(_ACTION_SERVER_FK, "integration_action", type_="foreignkey")
        op.drop_column("integration_action", "mcp_server_id")
        op.drop_index(_SERVER_PRODUCT_UNIQUE, table_name="mcp_server")
        op.drop_index(_SERVER_INTEGRATION_INDEX, table_name="mcp_server")
        op.drop_constraint(_SERVER_INTEGRATION_FK, "mcp_server", type_="foreignkey")
        op.drop_column("mcp_server", "product_key")
        op.drop_column("integration", "catalog_key")
        op.drop_column("mcp_server", "enabled")
        op.drop_column("mcp_server", "integration_id")

    with_bounded_lock_wait(
        op.get_bind(), restore_link, "Moving the MCP server link to integration"
    )
