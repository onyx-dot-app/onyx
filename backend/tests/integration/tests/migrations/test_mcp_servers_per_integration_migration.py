"""The MCP server link moves from integration.mcp_server_id to
mcp_server.integration_id, each MCP action records its server, and an
integration whose server was shared with a group can be deleted. A
downgrade drops a catalog integration that has no server and keeps a server
that is on. An integration has no Default
setting: the upgrade keeps it on for each user who had it on. Shares become
grants and group settings, and a private integration is given to its owner,
so nobody loses access."""

from collections.abc import Generator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Connection, Engine, bindparam, create_engine, text
from sqlalchemy.orm import Session

from onyx.configs.app_configs import (
    POSTGRES_DB,
    POSTGRES_HOST,
    POSTGRES_PASSWORD,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string
from onyx.db.enums import PluginInstallationPolicy
from onyx.db.integration_access import load_user_integration_states
from tests.integration.common_utils.reset import downgrade_postgres, upgrade_postgres

BEFORE = "6ab506e3279f"


@pytest.fixture
def engine() -> Generator[Engine, None, None]:
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
    downgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision=BEFORE)
    engine = create_engine(
        build_connection_string(
            db=POSTGRES_DB,
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
            host=POSTGRES_HOST,
            port=POSTGRES_PORT,
            db_api=SYNC_DB_API,
        )
    )
    try:
        yield engine
    finally:
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
        engine.dispose()


def _insert_server(conn: Connection, name: str) -> int:
    return conn.execute(
        text(
            "INSERT INTO mcp_server (owner, name, server_url, status, "
            "available_in_craft, is_public, sends_chat_file_ids, "
            "oauth_provider_mode, oauth_cimd_enabled) VALUES "
            "('admin@example.com', :name, 'https://mcp.example.com/mcp', "
            "'CREATED', false, true, false, 'AUTO_DISCOVERY', true) RETURNING id"
        ),
        {"name": name},
    ).scalar_one()


def test_upgrade_moves_the_server_link_and_tags_the_actions(engine: Engine) -> None:
    suffix = uuid4().hex[:8]
    with engine.begin() as conn:
        server_id = _insert_server(conn, f"linked-{suffix}")
        orphan_id = _insert_server(conn, f"orphan-{suffix}")
        integration_id = conn.execute(
            text(
                "INSERT INTO integration (kind, name, installation_policy, "
                "auth_mode, mcp_server_id) VALUES ('mcp', :name, 'AVAILABLE', "
                "'none', :server_id) RETURNING id"
            ),
            {"name": f"linked-{suffix}", "server_id": server_id},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO integration_action (integration_id, key, source, "
                "display_name) VALUES (:integration_id, 'search', 'mcp', 'Search')"
            ),
            {"integration_id": integration_id},
        )
        group_id = conn.execute(
            text(
                "INSERT INTO user_group (name, is_up_to_date, "
                "is_up_for_deletion) VALUES (:name, true, false) RETURNING id"
            ),
            {"name": f"mcp-group-{suffix}"},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO mcp_server__user_group (mcp_server_id, user_group_id) "
                "VALUES (:server_id, :group_id)"
            ),
            {"server_id": server_id, "group_id": group_id},
        )

    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")

    try:
        with engine.connect() as conn:
            assert conn.execute(
                text(
                    "SELECT s.integration_id, s.enabled, s.product_key, i.catalog_key "
                    "FROM mcp_server s JOIN integration i ON i.id = s.integration_id "
                    "WHERE s.id = :id"
                ),
                {"id": server_id},
            ).one() == (integration_id, True, None, None)
            assert (
                conn.execute(
                    text("SELECT count(*) FROM mcp_server WHERE id = :id"),
                    {"id": orphan_id},
                ).scalar_one()
                == 0
            )
            assert (
                conn.execute(
                    text(
                        "SELECT mcp_server_id FROM integration_action "
                        "WHERE integration_id = :id"
                    ),
                    {"id": integration_id},
                ).scalar_one()
                == server_id
            )
            assert (
                conn.execute(
                    text(
                        "SELECT count(*) FROM information_schema.columns "
                        "WHERE table_name = 'integration' "
                        "AND column_name = 'mcp_server_id'"
                    )
                ).scalar_one()
                == 0
            )
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM integration WHERE id = :id"), {"id": integration_id}
            )
            assert (
                conn.execute(
                    text("SELECT count(*) FROM mcp_server WHERE id = :id"),
                    {"id": server_id},
                ).scalar_one()
                == 0
            )
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM integration WHERE id = :id"), {"id": integration_id}
            )
            conn.execute(
                text("DELETE FROM user_group WHERE id = :id"), {"id": group_id}
            )


def test_a_downgrade_drops_a_catalog_integration_with_no_server(engine: Engine) -> None:
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
    with engine.begin() as conn:
        integration_id = conn.execute(
            text(
                "INSERT INTO integration (kind, name, installation_policy, "
                "auth_mode, catalog_key) VALUES ('mcp', :name, 'AVAILABLE', "
                "'individual', 'linear') RETURNING id"
            ),
            {"name": f"catalog-{uuid4().hex[:8]}"},
        ).scalar_one()

    downgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision=BEFORE)

    with engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM integration WHERE id = :id"),
                {"id": integration_id},
            ).scalar_one()
            == 0
        )


def _insert_product(
    conn: Connection, integration_id: int, product: str, enabled: bool
) -> int:
    return conn.execute(
        text(
            "INSERT INTO mcp_server (owner, name, server_url, status, "
            "available_in_craft, is_public, sends_chat_file_ids, "
            "oauth_provider_mode, oauth_cimd_enabled, integration_id, enabled, "
            "product_key) VALUES ('admin@example.com', :name, "
            "'https://mcp.example.com/mcp', 'CREATED', false, true, false, "
            "'AUTO_DISCOVERY', true, :integration_id, :enabled, :name) "
            "RETURNING id"
        ),
        {"name": product, "integration_id": integration_id, "enabled": enabled},
    ).scalar_one()


def test_a_downgrade_keeps_a_server_that_is_on(engine: Engine) -> None:
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
    with engine.begin() as conn:
        mixed, all_off = (
            conn.execute(
                text(
                    "INSERT INTO integration (kind, name, installation_policy, "
                    "auth_mode, catalog_key) VALUES ('mcp', :name, 'AVAILABLE', "
                    "'individual', 'google_workspace') RETURNING id"
                ),
                {"name": f"{tag}-{uuid4().hex[:8]}"},
            ).scalar_one()
            for tag in ("mixed", "all-off")
        )
        _insert_product(conn, mixed, "gmail", False)
        on = _insert_product(conn, mixed, "drive", True)
        first_off = _insert_product(conn, all_off, "gmail", False)
        _insert_product(conn, all_off, "drive", False)

    downgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision=BEFORE)

    try:
        with engine.connect() as conn:
            assert conn.execute(
                text(
                    "SELECT id, mcp_server_id, installation_policy FROM integration "
                    "WHERE id IN (:mixed, :all_off) ORDER BY id"
                ),
                {"mixed": mixed, "all_off": all_off},
            ).all() == [
                (mixed, on, "AVAILABLE"),
                (all_off, first_off, "NOT_AVAILABLE"),
            ]
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM mcp_server WHERE id IN (:on, :first_off)"),
                {"on": on, "first_off": first_off},
            )


def test_a_downgrade_names_the_kept_actions_by_their_tool_names(
    engine: Engine,
) -> None:
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
    settings = (
        '{"default": "ask", '
        '"actions": {"gmail__search": "allow", "drive__list": "blocked"}}'
    )
    with engine.begin() as conn:
        user_id = _insert_user(conn, "unprefix")
        integration_id = conn.execute(
            text(
                "INSERT INTO integration (kind, name, installation_policy, "
                "auth_mode, catalog_key) VALUES ('mcp', :name, 'AVAILABLE', "
                "'individual', 'google_workspace') RETURNING id"
            ),
            {"name": f"unprefix-{uuid4().hex[:8]}"},
        ).scalar_one()
        gmail = _insert_product(conn, integration_id, "gmail", True)
        drive = _insert_product(conn, integration_id, "drive", True)
        for server_id, key in ((gmail, "gmail__search"), (drive, "drive__list")):
            conn.execute(
                text(
                    "INSERT INTO integration_action (integration_id, key, source, "
                    "display_name, mcp_server_id) VALUES (:id, :key, 'mcp', :key, "
                    ":server_id)"
                ),
                {"id": integration_id, "key": key, "server_id": server_id},
            )
        for key, policy in (
            ("gmail__search", "blocked"),
            ("drive__list", "blocked"),
            ("", "ask"),
        ):
            conn.execute(
                text(
                    "INSERT INTO integration_action_policy (integration_id, action, "
                    "policy) VALUES (:id, :key, :policy)"
                ),
                {"id": integration_id, "key": key, "policy": policy},
            )
        persona_id = conn.execute(text("SELECT min(id) FROM persona")).scalar_one()
        conn.execute(
            text(
                "INSERT INTO persona__integration (persona_id, integration_id, "
                "action_settings) VALUES (:persona_id, :id, CAST(:settings AS jsonb))"
            ),
            {"persona_id": persona_id, "id": integration_id, "settings": settings},
        )
        task_id = conn.execute(
            text(
                "INSERT INTO scheduled_task (id, user_id, name, prompt, "
                "editor_mode, rrule) VALUES (:id, :user_id, 'Digest', 'Summarize', "
                "'advanced', 'FREQ=DAILY') RETURNING id"
            ),
            {"id": uuid4(), "user_id": user_id},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO scheduled_task__integration (scheduled_task_id, "
                "integration_id, action_settings) VALUES (:task_id, :id, "
                "CAST(:settings AS jsonb))"
            ),
            {"task_id": task_id, "id": integration_id, "settings": settings},
        )
        session_id = conn.execute(
            text(
                "INSERT INTO chat_session (id, user_id, persona_id, deleted, "
                "shared_status, onyxbot_flow) VALUES (:id, :user_id, :persona_id, "
                "false, 'PRIVATE', false) RETURNING id"
            ),
            {"id": uuid4(), "user_id": user_id, "persona_id": persona_id},
        ).scalar_one()
        message_id = conn.execute(
            text(
                "INSERT INTO chat_message (chat_session_id, message, token_count, "
                "message_type) VALUES (:session_id, 'hi', 1, 'ASSISTANT') "
                "RETURNING id"
            ),
            {"session_id": session_id},
        ).scalar_one()
        approvals = {
            key: conn.execute(
                text(
                    "INSERT INTO approval_request (id, chat_session_id, "
                    "chat_message_id, integration_id, action_id, tool_call_id, "
                    "tool_name, display_name, arguments) VALUES (:id, :session_id, "
                    ":message_id, :integration_id, :key, 'call', :key, :key, "
                    "'{}'::jsonb) RETURNING id"
                ),
                {
                    "id": uuid4(),
                    "session_id": session_id,
                    "message_id": message_id,
                    "integration_id": integration_id,
                    "key": key,
                },
            ).scalar_one()
            for key in ("gmail__search", "drive__list")
        }

    try:
        downgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision=BEFORE)

        with engine.connect() as conn:
            assert conn.execute(
                text("SELECT key FROM integration_action WHERE integration_id = :id"),
                {"id": integration_id},
            ).scalars().all() == ["search"]
            assert set(
                conn.execute(
                    text(
                        "SELECT action, policy FROM integration_action_policy "
                        "WHERE integration_id = :id"
                    ),
                    {"id": integration_id},
                ).all()
            ) == {("search", "blocked"), ("", "ask")}
            for link in ("persona__integration", "scheduled_task__integration"):
                assert conn.execute(
                    text(
                        f"SELECT action_settings FROM {link} WHERE integration_id = :id"
                    ),
                    {"id": integration_id},
                ).scalar_one() == {"default": "ask", "actions": {"search": "allow"}}
            assert {
                row.id: row.action_id
                for row in conn.execute(
                    text(
                        "SELECT id, action_id FROM approval_request "
                        "WHERE chat_session_id = :id"
                    ),
                    {"id": session_id},
                )
            } == {
                approvals["gmail__search"]: "search",
                approvals["drive__list"]: "drive__list",
            }
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM scheduled_task WHERE id = :id"), {"id": task_id}
            )
            conn.execute(
                text("DELETE FROM chat_session WHERE id = :id"), {"id": session_id}
            )
            conn.execute(
                text("DELETE FROM integration WHERE id = :id"), {"id": integration_id}
            )
            conn.execute(
                text("DELETE FROM mcp_server WHERE id IN (:gmail, :drive)"),
                {"gmail": gmail, "drive": drive},
            )
            conn.execute(text('DELETE FROM "user" WHERE id = :id'), {"id": user_id})


def _insert_user(
    conn: Connection,
    tag: str,
    *,
    is_active: bool = True,
    account_type: str = "STANDARD",
) -> UUID:
    user_id = uuid4()
    conn.execute(
        text(
            'INSERT INTO "user" (id, email, hashed_password, is_active, '
            "is_superuser, is_verified, account_type) VALUES (:id, :email, '', "
            ":is_active, false, true, :account_type)"
        ),
        {
            "id": user_id,
            "email": f"default-setting-{tag}-{uuid4().hex[:8]}@example.com",
            "is_active": is_active,
            "account_type": account_type,
        },
    )
    return user_id


def _insert_integration(conn: Connection, name: str, policy: str) -> int:
    return conn.execute(
        text(
            "INSERT INTO integration (kind, name, installation_policy, auth_mode, "
            "mcp_server_id) VALUES ('mcp', :name, :policy, 'none', :server_id) "
            "RETURNING id"
        ),
        {"name": name, "policy": policy, "server_id": _insert_server(conn, name)},
    ).scalar_one()


def test_upgrade_keeps_default_integrations_on_for_their_users(engine: Engine) -> None:
    suffix = uuid4().hex[:8]
    with engine.begin() as conn:
        kept, turned_off, grouped, outside = (
            _insert_user(conn, tag) for tag in ("kept", "off", "grouped", "outside")
        )
        inactive = _insert_user(conn, "inactive", is_active=False)
        bot = _insert_user(conn, "bot", account_type="BOT")
        company = _insert_integration(conn, f"company-{suffix}", "DEFAULT")
        for_group = _insert_integration(conn, f"group-{suffix}", "NOT_AVAILABLE")
        group_id = conn.execute(
            text(
                "INSERT INTO user_group (name, is_up_to_date, "
                "is_up_for_deletion) VALUES (:name, true, false) RETURNING id"
            ),
            {"name": f"default-group-{suffix}"},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO user__user_group (user_group_id, user_id, is_curator) "
                "VALUES (:group_id, :user_id, false)"
            ),
            {"group_id": group_id, "user_id": grouped},
        )
        conn.execute(
            text(
                "INSERT INTO integration__user_group (integration_id, user_group_id, "
                "installation_policy) VALUES (:id, :group_id, 'DEFAULT')"
            ),
            {"id": for_group, "group_id": group_id},
        )
        conn.execute(
            text(
                "INSERT INTO user_integration_preference (user_id, integration_id, "
                "enabled) VALUES (:user_id, :id, false)"
            ),
            {"user_id": turned_off, "id": company},
        )

    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")

    try:
        with engine.begin() as conn:
            later = _insert_user(conn, "later")
        with engine.connect() as conn:
            choices = {
                (row.user_id, row.integration_id): row.enabled
                for row in conn.execute(
                    text(
                        "SELECT user_id, integration_id, enabled "
                        "FROM user_integration_preference "
                        "WHERE integration_id IN (:company, :for_group)"
                    ),
                    {"company": company, "for_group": for_group},
                )
            }
            assert choices[(kept, company)] is True
            assert choices[(turned_off, company)] is False
            assert choices[(grouped, company)] is True
            assert choices[(grouped, for_group)] is True
            assert (outside, for_group) not in choices
            assert (later, company) not in choices
            # Only active standard users get a choice.
            assert (inactive, company) not in choices
            assert (bot, company) not in choices
            assert conn.execute(
                text(
                    "SELECT installation_policy FROM integration "
                    "WHERE id IN (:company, :for_group) ORDER BY id"
                ),
                {"company": company, "for_group": for_group},
            ).scalars().all() == ["AVAILABLE", "NOT_AVAILABLE"]
            assert (
                conn.execute(
                    text(
                        "SELECT installation_policy FROM integration__user_group "
                        "WHERE integration_id = :id"
                    ),
                    {"id": for_group},
                ).scalar_one()
                == "AVAILABLE"
            )
        with Session(engine) as session:
            (state,) = load_user_integration_states([later], session, [company])
        # A user added later connects the integration first.
        assert state.turned_on is False
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM integration WHERE id IN (:company, :for_group)"),
                {"company": company, "for_group": for_group},
            )
            conn.execute(
                text("DELETE FROM user__user_group WHERE user_group_id = :id"),
                {"id": group_id},
            )
            conn.execute(
                text("DELETE FROM user_group WHERE id = :id"), {"id": group_id}
            )
            conn.execute(
                text('DELETE FROM "user" WHERE id IN :ids').bindparams(
                    bindparam("ids", expanding=True)
                ),
                {"ids": [kept, turned_off, grouped, outside, inactive, bot, later]},
            )


def test_an_integration_that_an_admin_turned_off_keeps_its_people(
    engine: Engine,
) -> None:
    """6ab506e3279f makes it Not available and keeps its owner, shares and
    group rows; this upgrade then gives them to the owner and the shares."""
    downgrade_postgres(
        database=POSTGRES_DB, config_name="alembic", revision="091ae50c8c04"
    )
    suffix = uuid4().hex[:8]
    with engine.begin() as conn:
        owner, shared = (_insert_user(conn, tag) for tag in ("off-owner", "off-share"))
        conn.execute(
            text('UPDATE "user" SET is_group_manager = true WHERE id = :id'),
            {"id": owner},
        )
        turned_off = _insert_integration(conn, f"turned-off-{suffix}", "AVAILABLE")
        conn.execute(
            text(
                "UPDATE integration SET enabled = false, owner_user_id = :owner "
                "WHERE id = :id"
            ),
            {"id": turned_off, "owner": owner},
        )
        conn.execute(
            text(
                "INSERT INTO integration__user (integration_id, user_id) "
                "VALUES (:id, :user_id)"
            ),
            {"id": turned_off, "user_id": shared},
        )
        group_id, share_group_id = (
            conn.execute(
                text(
                    "INSERT INTO user_group (name, is_up_to_date, "
                    "is_up_for_deletion) VALUES (:name, true, false) RETURNING id"
                ),
                {"name": f"turned-off-{tag}-{suffix}"},
            ).scalar_one()
            for tag in ("setting", "share")
        )
        conn.execute(
            text(
                "INSERT INTO integration__user_group (integration_id, user_group_id, "
                "installation_policy) VALUES (:id, :group_id, 'REQUIRED')"
            ),
            {"id": turned_off, "group_id": group_id},
        )
        conn.execute(
            text(
                "INSERT INTO integration__user_group (integration_id, user_group_id, "
                "permission) VALUES (:id, :group_id, 'VIEWER')"
            ),
            {"id": turned_off, "group_id": share_group_id},
        )

    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")

    try:
        with engine.connect() as conn:
            assert conn.execute(
                text(
                    "SELECT installation_policy, owner_user_id FROM integration "
                    "WHERE id = :id"
                ),
                {"id": turned_off},
            ).one() == ("NOT_AVAILABLE", owner)
            assert set(
                conn.execute(
                    text(
                        "SELECT user_id FROM integration__user "
                        "WHERE integration_id = :id"
                    ),
                    {"id": turned_off},
                ).scalars()
            ) == {owner, shared}
            assert set(
                conn.execute(
                    text(
                        "SELECT user_group_id, installation_policy "
                        "FROM integration__user_group WHERE integration_id = :id"
                    ),
                    {"id": turned_off},
                ).tuples()
            ) == {(group_id, "REQUIRED"), (share_group_id, "AVAILABLE")}
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM integration WHERE id = :id"), {"id": turned_off}
            )
            conn.execute(
                text("DELETE FROM user_group WHERE id IN (:a, :b)"),
                {"a": group_id, "b": share_group_id},
            )
            conn.execute(
                text('DELETE FROM "user" WHERE id IN :ids').bindparams(
                    bindparam("ids", expanding=True)
                ),
                {"ids": [owner, shared]},
            )


def test_upgrade_keeps_the_people_who_had_each_integration(engine: Engine) -> None:
    suffix = uuid4().hex[:8]
    with engine.begin() as conn:
        owner, shared, group_member = (
            _insert_user(conn, tag) for tag in ("owner", "shared", "group-member")
        )
        private = _insert_integration(conn, f"private-{suffix}", "NOT_AVAILABLE")
        with_shares = _insert_integration(conn, f"shares-{suffix}", "NOT_AVAILABLE")
        available = _insert_integration(conn, f"available-{suffix}", "AVAILABLE")
        required = _insert_integration(conn, f"required-{suffix}", "REQUIRED")
        conn.execute(
            text(
                "UPDATE integration SET owner_user_id = :owner WHERE id IN "
                "(:private, :with_shares, :available, :required)"
            ),
            {
                "owner": owner,
                "private": private,
                "with_shares": with_shares,
                "available": available,
                "required": required,
            },
        )
        conn.execute(
            text(
                "INSERT INTO integration__user (integration_id, user_id) "
                "VALUES (:id, :user_id)"
            ),
            {"id": with_shares, "user_id": shared},
        )
        group_id = conn.execute(
            text(
                "INSERT INTO user_group (name, is_up_to_date, "
                "is_up_for_deletion) VALUES (:name, true, false) RETURNING id"
            ),
            {"name": f"shares-group-{suffix}"},
        ).scalar_one()
        # A group share with no setting gave the company setting, also Required.
        for shared_with_group in (with_shares, required):
            conn.execute(
                text(
                    "INSERT INTO integration__user_group (integration_id, "
                    "user_group_id, permission) VALUES (:id, :group_id, 'VIEWER')"
                ),
                {"id": shared_with_group, "group_id": group_id},
            )
        conn.execute(
            text(
                "INSERT INTO user__user_group (user_group_id, user_id, is_curator) "
                "VALUES (:group_id, :user_id, false)"
            ),
            {"group_id": group_id, "user_id": group_member},
        )
        # The owner's only group gives Off for the Available integration.
        off_group = conn.execute(
            text(
                "INSERT INTO user_group (name, is_up_to_date, "
                "is_up_for_deletion) VALUES (:name, true, false) RETURNING id"
            ),
            {"name": f"off-group-{suffix}"},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO user__user_group (user_group_id, user_id, is_curator) "
                "VALUES (:group_id, :user_id, false)"
            ),
            {"group_id": off_group, "user_id": owner},
        )
        conn.execute(
            text(
                "INSERT INTO integration__user_group (integration_id, user_group_id, "
                "installation_policy) VALUES (:id, :group_id, 'NOT_AVAILABLE')"
            ),
            {"id": available, "group_id": off_group},
        )

    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")

    ids = [private, with_shares, available, required]
    try:
        with engine.connect() as conn:
            grants = {
                (row.integration_id, row.user_id)
                for row in conn.execute(
                    text(
                        "SELECT integration_id, user_id FROM integration__user "
                        "WHERE integration_id IN :ids"
                    ).bindparams(bindparam("ids", expanding=True)),
                    {"ids": ids},
                )
            }
            # Each owner keeps its integrations, also when its groups are Off.
            assert grants == {
                (private, owner),
                (with_shares, owner),
                (with_shares, shared),
                (available, owner),
                (required, owner),
            }
            assert conn.execute(
                text(
                    "SELECT user_group_id, installation_policy "
                    "FROM integration__user_group WHERE integration_id = :id"
                ),
                {"id": with_shares},
            ).one() == (group_id, "AVAILABLE")
            assert {
                row[0]: row[1]
                for row in conn.execute(
                    text(
                        "SELECT id, installation_policy FROM integration "
                        "WHERE id IN :ids"
                    ).bindparams(bindparam("ids", expanding=True)),
                    {"ids": ids},
                )
            } == {
                private: "NOT_AVAILABLE",
                with_shares: "NOT_AVAILABLE",
                available: "AVAILABLE",
                required: "REQUIRED",
            }
        with Session(engine) as session:
            assert {
                state.integration_id: state.installation_policy
                for state in load_user_integration_states(
                    [group_member], session, [with_shares, required]
                )
            } == {
                with_shares: PluginInstallationPolicy.AVAILABLE,
                required: PluginInstallationPolicy.REQUIRED,
            }
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM integration WHERE id IN :ids").bindparams(
                    bindparam("ids", expanding=True)
                ),
                {"ids": ids},
            )
            conn.execute(
                text("DELETE FROM user__user_group WHERE user_group_id IN (:a, :b)"),
                {"a": group_id, "b": off_group},
            )
            conn.execute(
                text("DELETE FROM user_group WHERE id IN (:a, :b)"),
                {"a": group_id, "b": off_group},
            )
            conn.execute(
                text('DELETE FROM "user" WHERE id IN :ids').bindparams(
                    bindparam("ids", expanding=True)
                ),
                {"ids": [owner, shared, group_member]},
            )
