"""Integration action references by id

Revision ID: 5d1e8c3a9f72
Revises: 5c1e7a9b3d20
Create Date: 2026-12-11 12:00:00.000000

Every reference to an integration action points at integration_action.id:
the policies, the agent and task settings, the approvals and the chat tool
options. Before the upgrade they copy the action key. Each key of an
integration has one row, so each key maps to one id.

- integration_action.available: false for a row that no listing has
  confirmed. A REST or GraphQL app gets a row for its "Any other request"
  action when it has stored rows.
- A key that a policy or an agent or task setting names with no row gets a
  row with available false, so the choice survives until the next listing
  confirms the tool or deletes the row with its references.
- integration_action_policy.action_id replaces action; NULL is the default
  row. The policies of mcp.unclassifiable go: that request stays Blocked.
- persona__integration_action and scheduled_task__integration_action hold
  the setting and the argument overrides of each action of a link, and
  default_policy on the link holds its default. A link whose JSON the code
  refuses gets default_policy blocked and no action rows, as the code
  blocks such a link. action_settings goes.
- approval_request.integration_action_id points at the action;
  builtin_action holds the key of a built-in action. A pending request
  whose key has no row expires.
- Pending VM command requests (action_approval) expire; the proxy restarts
  with the deploy.
- chat_session.tool_options and the tool options of a parked run name
  actions by id. A name with no row is dropped; a preferred action with no
  row becomes null.

The DDL runs in with_bounded_lock_wait in the schema's migration
transaction. integration_action, integration_action_policy, the link tables
and approval_request hold a few rows for each tool, choice and approval of a
tenant (approval_request: at most a few dozen rows per schema), so their
foreign keys are added valid and their indexes are built plainly. The
updates of chat_session and chat_response_checkpoint write only the rows
whose tool options name an action, found with a JSON path filter.

The downgrade turns each id back into the key, and deletes the rows with
available false and the "Any other request" rows of REST and GraphQL apps,
which the previous release does not have.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "5d1e8c3a9f72"
down_revision = "5c1e7a9b3d20"
branch_labels = None
depends_on = None

_UNCLASSIFIABLE = "mcp.unclassifiable"
_OTHER_REQUEST = "unspecified"
_LINK_VALUES = "('inherit', 'allow', 'auto', 'ask', 'blocked')"
_POLICY_FK = "fk_integration_action_policy_action_id"
_POLICY_ACTION_INDEX = "ix_integration_action_policy_action_id"
_APPROVAL_FK = "fk_approval_request_integration_action_id"
_APPROVAL_INDEX = "ix_approval_request_session_action"
# Each unique index of the policies, with the columns before the action and
# the scope it covers.
_POLICY_UNIQUE_INDEXES = (
    (
        "uq_integration_action_policy_admin",
        ["integration_id"],
        "user_id IS NULL AND user_group_id IS NULL",
    ),
    (
        "uq_integration_action_policy_user",
        ["user_id", "integration_id"],
        "user_id IS NOT NULL",
    ),
    (
        "uq_integration_action_policy_user_group",
        ["user_group_id", "integration_id"],
        "user_group_id IS NOT NULL",
    ),
)
# (link table, owner column, owner type, action table)
_LINKS = (
    ("persona__integration", "persona_id", sa.Integer(), "persona__integration_action"),
    (
        "scheduled_task__integration",
        "scheduled_task_id",
        postgresql.UUID(as_uuid=True),
        "scheduled_task__integration_action",
    ),
)


def _object(expression: str) -> str:
    return (
        f"CASE WHEN jsonb_typeof({expression}) = 'object' "
        f"THEN {expression} ELSE '{{}}'::jsonb END"
    )


# The action_settings of link l that ActionSettings accepts. The code blocks
# each action of a link that it refuses.
_VALID_SETTINGS = f"""(
    jsonb_typeof(l.action_settings) = 'object'
    AND coalesce(l.action_settings ->> 'default', 'inherit') IN {_LINK_VALUES}
    AND coalesce(jsonb_typeof(l.action_settings -> 'actions'), 'object') = 'object'
    AND coalesce(
        jsonb_typeof(l.action_settings -> 'argument_overrides'), 'object'
    ) = 'object'
    AND NOT EXISTS (
        SELECT 1 FROM jsonb_each({_object("l.action_settings -> 'actions'")}) v
        WHERE jsonb_typeof(v.value) <> 'string'
           OR v.value #>> '{{}}' NOT IN {_LINK_VALUES}
    )
    AND NOT EXISTS (
        SELECT 1
        FROM jsonb_each({_object("l.action_settings -> 'argument_overrides'")}) o
        WHERE jsonb_typeof(o.value) <> 'object'
           OR EXISTS (
               SELECT 1 FROM jsonb_each(o.value) a
               WHERE jsonb_typeof(a.value) <> 'string' OR btrim(a.key) = ''
           )
    )
)"""

# The keys that the settings of link l name.
_SETTING_KEYS = f"""(
    SELECT jsonb_object_keys({_object("l.action_settings -> 'actions'")}) AS key
    UNION
    SELECT jsonb_object_keys({_object("l.action_settings -> 'argument_overrides'")})
)"""


def _option_names(table: str, column: str, key: str | None) -> str:
    """The (integration id as text, action name) pairs that the tool options
    in ``column`` of ``table`` (or at ``key`` of that JSON column) name."""
    options = f"t.{column}" if key is None else f"(t.{column} -> '{key}')"

    def array(expression: str) -> str:
        return (
            f"CASE WHEN jsonb_typeof({expression}) = 'array' "
            f"THEN {expression} ELSE '[]'::jsonb END"
        )

    allowed = array(f"{options} -> 'allowed'")
    actions = array("e.value -> 'actions'")
    return (
        "SELECT e.value ->> 'integration_id' AS integration_id, x.value AS key "
        f"FROM {table} t "
        f"CROSS JOIN LATERAL jsonb_array_elements({allowed}) e "
        f"CROSS JOIN LATERAL jsonb_array_elements_text({actions}) x "
        f"WHERE jsonb_typeof({options}) = 'object' "
        "AND e.value ->> 'type' = 'integration' "
        "UNION "
        f"SELECT {options} -> 'preferred' ->> 'integration_id', "
        f"{options} -> 'preferred' ->> 'action' "
        f"FROM {table} t WHERE jsonb_typeof({options}) = 'object' "
        f"AND {options} -> 'preferred' ->> 'type' = 'action' "
        f"AND {options} -> 'preferred' ->> 'action' IS NOT NULL"
    )


def _insert_stubs() -> None:
    # The other-request action of a REST or GraphQL app that has stored
    # actions; an app with none writes all of its actions on the first read.
    # First, so a stub of the same key does not hold its place.
    op.execute(
        "INSERT INTO integration_action (integration_id, key, source, "
        "display_name, description, default_policy) "
        f"SELECT i.id, '{_OTHER_REQUEST}', 'external_app', 'Any other request', "
        "'A request to ' || i.name || ' that is no other action.', 'ask' "
        "FROM integration i WHERE i.kind = 'api' AND i.api_app_id IS NOT NULL "
        "AND EXISTS (SELECT 1 FROM integration_action a "
        "WHERE a.integration_id = i.id AND a.available) "
        "ON CONFLICT (integration_id, key) DO NOTHING"
    )
    # Each key that a policy, a setting, chat tool options or a session
    # grant names with no row.
    referenced = " UNION ".join(
        [
            "SELECT integration_id::text, action AS key FROM integration_action_policy "
            f"WHERE action NOT IN ('', '{_UNCLASSIFIABLE}')",
            *(
                f"SELECT l.integration_id::text, k.key FROM {link} l "
                f"CROSS JOIN LATERAL {_SETTING_KEYS} k WHERE {_VALID_SETTINGS}"
                for link, _, _, _ in _LINKS
            ),
            _option_names("chat_session", "tool_options", None),
            _option_names("chat_response_checkpoint", "state", "tool_options"),
            "SELECT integration_id::text, action_id FROM approval_request "
            "WHERE integration_id IS NOT NULL AND decided_via = 'SESSION_GRANT'",
        ]
    )
    op.execute(
        "INSERT INTO integration_action "
        "(integration_id, key, source, display_name, available) "
        "SELECT i.id, r.key, "
        "CASE WHEN i.kind = 'mcp' THEN 'mcp' ELSE 'external_app' END, r.key, false "
        f"FROM ({referenced}) r(integration_id, key) "
        "JOIN integration i ON i.id::text = r.integration_id "
        f"WHERE r.key IS NOT NULL AND r.key NOT LIKE 'onyx:%' "
        f"AND r.key NOT IN ('', '{_UNCLASSIFIABLE}') "
        "ON CONFLICT (integration_id, key) DO NOTHING"
    )


def _policies_to_ids() -> None:
    op.add_column("integration_action_policy", sa.Column("action_id", sa.Integer()))
    op.execute(
        "UPDATE integration_action_policy p SET action_id = a.id "
        "FROM integration_action a "
        "WHERE a.integration_id = p.integration_id AND a.key = p.action "
        "AND p.action <> ''"
    )
    op.execute(
        "DELETE FROM integration_action_policy WHERE action <> '' AND action_id IS NULL"
    )
    for name, _, _ in _POLICY_UNIQUE_INDEXES:
        op.drop_index(name, table_name="integration_action_policy")
    op.drop_column("integration_action_policy", "action")
    op.create_foreign_key(  # migration-design: allow not-valid - integration_action_policy holds the admin and user choices of a tenant's actions; the check reads its rows in this transaction
        _POLICY_FK,
        "integration_action_policy",
        "integration_action",
        ["action_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(  # migration-design: allow blocking-index - integration_action_policy holds the admin and user choices of a tenant's actions; the lock lasts until this schema's migration commits
        _POLICY_ACTION_INDEX, "integration_action_policy", ["action_id"]
    )
    for name, columns, scope in _POLICY_UNIQUE_INDEXES:
        op.create_index(  # migration-design: allow blocking-index - integration_action_policy holds the admin and user choices of a tenant's actions; the lock lasts until this schema's migration commits
            name,
            "integration_action_policy",
            [*columns, sa.text("COALESCE(action_id, 0)")],
            unique=True,
            postgresql_where=sa.text(scope),
        )


def _settings_to_rows() -> None:
    for link, owner, owner_type, table in _LINKS:
        op.create_table(
            table,
            sa.Column(owner, owner_type, primary_key=True),
            sa.Column(
                "integration_action_id",
                sa.Integer(),
                sa.ForeignKey("integration_action.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("integration_id", sa.Integer(), nullable=False),
            sa.Column("policy", sa.String(), nullable=True),
            sa.Column(
                "argument_overrides",
                postgresql.JSONB(),
                nullable=False,
                server_default=sa.text("'{}'::jsonb"),
            ),
            sa.ForeignKeyConstraint(
                [owner, "integration_id"],
                [f"{link}.{owner}", f"{link}.integration_id"],
                ondelete="CASCADE",
                name=f"fk_{table}_link",
            ),
            sa.CheckConstraint(f"policy IN {_LINK_VALUES}", name=f"ck_{table}_policy"),
        )
        op.create_index(  # migration-design: allow blocking-index - the table is created empty in this revision
            f"ix_{table}_integration_action_id", table, ["integration_action_id"]
        )
        op.add_column(
            link,
            sa.Column(
                "default_policy",
                sa.String(),
                nullable=False,
                server_default="inherit",
            ),
        )
        op.execute(
            f"UPDATE {link} l SET default_policy = CASE WHEN {_VALID_SETTINGS} "
            "THEN coalesce(l.action_settings ->> 'default', 'inherit') "
            "ELSE 'blocked' END"
        )
        policy = "l.action_settings -> 'actions' ->> k.key"
        overrides = (
            "coalesce(l.action_settings -> 'argument_overrides' -> k.key, '{}'::jsonb)"
        )
        op.execute(
            f"INSERT INTO {table} "
            f"({owner}, integration_action_id, integration_id, policy, "
            "argument_overrides) "
            f"SELECT l.{owner}, a.id, l.integration_id, {policy}, {overrides} "
            f"FROM {link} l CROSS JOIN LATERAL {_SETTING_KEYS} k "
            "JOIN integration_action a "
            "ON a.integration_id = l.integration_id AND a.key = k.key "
            f"WHERE {_VALID_SETTINGS} "
            f"AND ({policy} IS NOT NULL OR {overrides} <> '{{}}'::jsonb)"
        )
        op.create_check_constraint(  # migration-design: allow not-valid - the link tables hold one row for each integration of an agent or a task; the check reads their rows in this transaction
            f"ck_{link}_default_policy",
            link,
            f"default_policy IN {_LINK_VALUES}",
        )
        op.drop_column(link, "action_settings")


def _approvals_to_ids() -> None:
    op.add_column("approval_request", sa.Column("integration_action_id", sa.Integer()))
    op.add_column("approval_request", sa.Column("builtin_action", sa.String()))
    op.execute(
        "UPDATE approval_request r SET integration_action_id = a.id "
        "FROM integration_action a "
        "WHERE a.integration_id = r.integration_id AND a.key = r.action_id"
    )
    op.execute(
        "UPDATE approval_request SET builtin_action = action_id "
        "WHERE integration_id IS NULL AND action_id LIKE 'onyx:%'"
    )
    # A run parked before the upgrade saved no action id for its calls, so it
    # cannot resume an integration call: its pending requests expire.
    op.execute(
        "UPDATE approval_request SET decision = 'EXPIRED', decided_at = now() "
        "WHERE decision IS NULL AND builtin_action IS NULL"
    )
    op.execute(
        "UPDATE action_approval SET decision = 'EXPIRED', decided_at = now() "
        "WHERE decision IS NULL"
    )
    op.drop_index(_APPROVAL_INDEX, table_name="approval_request")
    op.drop_column("approval_request", "action_id")
    op.create_foreign_key(  # migration-design: allow not-valid - approval_request holds at most a few dozen rows per schema; the check reads its rows in this transaction
        _APPROVAL_FK,
        "approval_request",
        "integration_action",
        ["integration_action_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(  # migration-design: allow blocking-index - approval_request holds at most a few dozen rows per schema; the lock lasts until this schema's migration commits
        _APPROVAL_INDEX,
        "approval_request",
        ["chat_session_id", "integration_action_id"],
    )


def _rewrite_tool_options(
    table: str, column: str, key: str | None, to_ids: bool
) -> None:
    """Rewrite the integration actions of the tool options in ``column``
    of ``table`` (or at ``key`` of that JSON column): names to ids, or
    with ``to_ids`` False, ids to names."""
    options = f"t.{column}" if key is None else f"(t.{column} -> '{key}')"
    if to_ids:
        old_field, new_field = "actions", "action_ids"
        element = "jsonb_array_elements_text"
        match = "a.key = x.value"
        value = "a.id"
        preferred_match = (
            f"a.integration_id::text = {options} -> 'preferred' ->> 'integration_id' "
            f"AND a.key = {options} -> 'preferred' ->> 'action'"
        )
        preferred_value = (
            "jsonb_build_object('type', 'action', "
            "'integration_id', a.integration_id, 'action_id', a.id)"
        )
        preferred_filter = '$.preferred ? (@.type == "action" && exists(@.action))'
    else:
        old_field, new_field = "action_ids", "actions"
        element = "jsonb_array_elements_text"
        match = "a.id::text = x.value"
        value = "a.key"
        preferred_match = f"a.id::text = {options} -> 'preferred' ->> 'action_id'"
        preferred_value = (
            "jsonb_build_object('type', 'action', "
            "'integration_id', a.integration_id, 'action', a.key)"
        )
        preferred_filter = '$.preferred ? (@.type == "action" && exists(@.action_id))'
    allowed = (
        f"CASE WHEN jsonb_typeof({options} -> 'allowed') = 'array' "
        "THEN jsonb_build_object('allowed', coalesce(("
        "SELECT jsonb_agg(CASE WHEN e.value ->> 'type' = 'integration' "
        f"AND jsonb_typeof(e.value -> '{old_field}') = 'array' "
        f"THEN (e.value - '{old_field}') || jsonb_build_object('{new_field}', "
        f"coalesce((SELECT jsonb_agg({value} ORDER BY x.n) "
        f"FROM {element}(e.value -> '{old_field}') WITH ORDINALITY x(value, n) "
        "JOIN integration_action a "
        f"ON a.integration_id::text = e.value ->> 'integration_id' AND {match}"
        "), '[]'::jsonb)) "
        "ELSE e.value END ORDER BY e.n) "
        f"FROM jsonb_array_elements({options} -> 'allowed') "
        "WITH ORDINALITY e(value, n)), '[]'::jsonb)) "
        "ELSE '{}'::jsonb END"
    )
    preferred = (
        f"CASE WHEN {options} @? '{preferred_filter}' "
        "THEN jsonb_build_object('preferred', coalesce(("
        f"SELECT {preferred_value} FROM integration_action a "
        f"WHERE {preferred_match}), 'null'::jsonb)) "
        "ELSE '{}'::jsonb END"
    )
    rewritten = f"{options} || {allowed} || {preferred}"
    new_value = (
        rewritten if key is None else f"jsonb_set(t.{column}, '{{{key}}}', {rewritten})"
    )
    allowed_filter = (
        f'$.allowed[*] ? (@.type == "integration" && exists(@.{old_field}))'
    )
    op.execute(
        f"UPDATE {table} t SET {column} = {new_value} "
        f"WHERE jsonb_typeof({options}) = 'object' "
        f"AND ({options} @? '{allowed_filter}' OR {options} @? '{preferred_filter}')"
    )


def _rewrite_all_tool_options(to_ids: bool) -> None:
    _rewrite_tool_options("chat_session", "tool_options", None, to_ids)
    # A parked run keeps the tool options of its turn.
    _rewrite_tool_options("chat_response_checkpoint", "state", "tool_options", to_ids)


def upgrade() -> None:
    def to_ids() -> None:
        op.add_column(
            "integration_action",
            sa.Column(
                "available",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            ),
        )
        _insert_stubs()
        _policies_to_ids()
        _settings_to_rows()
        _approvals_to_ids()
        _rewrite_all_tool_options(to_ids=True)
        # A saved MCP form names the tool that asked by its action id; a form
        # whose tool has no row continues no call.
        op.execute(
            "UPDATE question_request q SET elicitation = (q.elicitation - 'tool_key') "
            "|| jsonb_build_object('integration_action_id', ("
            "SELECT a.id FROM integration_action a "
            "WHERE a.integration_id::text = q.elicitation ->> 'integration_id' "
            "AND a.key = q.elicitation ->> 'tool_key')) "
            "WHERE jsonb_typeof(q.elicitation) = 'object' "
            "AND q.elicitation ? 'tool_key'"
        )

    with_bounded_lock_wait(
        op.get_bind(), to_ids, "Pointing integration action references at ids"
    )


def downgrade() -> None:
    def to_keys() -> None:
        _rewrite_all_tool_options(to_ids=False)
        op.execute(
            "UPDATE question_request q SET elicitation = "
            "(q.elicitation - 'integration_action_id') "
            "|| jsonb_build_object('tool_key', coalesce(("
            "SELECT a.key FROM integration_action a "
            "WHERE a.id::text = q.elicitation ->> 'integration_action_id'), '')) "
            "WHERE jsonb_typeof(q.elicitation) = 'object' "
            "AND q.elicitation ? 'integration_action_id'"
        )

        op.add_column("approval_request", sa.Column("action_id", sa.String()))
        op.execute(
            "UPDATE approval_request r SET action_id = coalesce(r.builtin_action, "
            "(SELECT a.key FROM integration_action a "
            "WHERE a.id = r.integration_action_id), r.tool_name)"
        )
        op.alter_column("approval_request", "action_id", nullable=False)
        op.drop_index(_APPROVAL_INDEX, table_name="approval_request")
        op.drop_constraint(_APPROVAL_FK, "approval_request", type_="foreignkey")
        op.drop_column("approval_request", "integration_action_id")
        op.drop_column("approval_request", "builtin_action")
        op.create_index(
            _APPROVAL_INDEX,
            "approval_request",
            ["chat_session_id", "gated_app_id", "action_id"],
        )

        for link, owner, _, table in _LINKS:
            op.add_column(
                link,
                sa.Column(
                    "action_settings",
                    postgresql.JSONB(),
                    nullable=False,
                    server_default=sa.text("'{}'::jsonb"),
                ),
            )
            op.execute(
                f"UPDATE {link} l SET action_settings = "
                "CASE WHEN l.default_policy = 'inherit' THEN '{}'::jsonb "
                "ELSE jsonb_build_object('default', l.default_policy) END "
                "|| coalesce((SELECT jsonb_build_object('actions', "
                "jsonb_object_agg(a.key, s.policy)) "
                f"FROM {table} s JOIN integration_action a "
                "ON a.id = s.integration_action_id "
                f"WHERE s.{owner} = l.{owner} "
                "AND s.integration_id = l.integration_id "
                "AND s.policy IS NOT NULL HAVING count(*) > 0), '{}'::jsonb) "
                "|| coalesce((SELECT jsonb_build_object('argument_overrides', "
                "jsonb_object_agg(a.key, s.argument_overrides)) "
                f"FROM {table} s JOIN integration_action a "
                "ON a.id = s.integration_action_id "
                f"WHERE s.{owner} = l.{owner} "
                "AND s.integration_id = l.integration_id "
                "AND s.argument_overrides <> '{}'::jsonb HAVING count(*) > 0), "
                "'{}'::jsonb)"
            )
            op.drop_constraint(f"ck_{link}_default_policy", link, type_="check")
            op.drop_column(link, "default_policy")
            op.drop_table(table)

        op.add_column(
            "integration_action_policy",
            sa.Column("action", sa.String(), nullable=False, server_default=""),
        )
        op.execute(
            "UPDATE integration_action_policy p SET action = a.key "
            "FROM integration_action a WHERE a.id = p.action_id"
        )
        for name, _, _ in _POLICY_UNIQUE_INDEXES:
            op.drop_index(name, table_name="integration_action_policy")
        op.drop_index(_POLICY_ACTION_INDEX, table_name="integration_action_policy")
        op.drop_constraint(_POLICY_FK, "integration_action_policy", type_="foreignkey")
        op.drop_column("integration_action_policy", "action_id")
        for name, columns, scope in _POLICY_UNIQUE_INDEXES:
            op.create_index(
                name,
                "integration_action_policy",
                [*columns, "action"],
                unique=True,
                postgresql_where=sa.text(scope),
            )

        op.execute("DELETE FROM integration_action WHERE NOT available")
        op.execute(
            f"DELETE FROM integration_action WHERE key = '{_OTHER_REQUEST}' "
            "AND source = 'external_app' AND integration_id IN "
            "(SELECT id FROM integration WHERE api_app_id IS NOT NULL)"
        )
        op.drop_column("integration_action", "available")

    with_bounded_lock_wait(
        op.get_bind(), to_keys, "Pointing integration action references at keys"
    )
