"""Action rows keep their id while the tool exists, so the policies and
agent settings that point at them stay. Only an admin listing that sees
every tool deletes the tools that it leaves out, and a deleted tool takes
its policies and settings with it."""

from collections.abc import Callable, Generator
from unittest.mock import patch
from uuid import uuid4

import pytest
from mcp.types import Tool as MCPLibTool
from mcp.types import ToolAnnotations
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from onyx.db.enums import (
    IntegrationActionPolicyValue,
    IntegrationActionSource,
    IntegrationAuthMode,
    LinkValue,
)
from onyx.db.integration import (
    get_integration_by_id,
    list_integration_actions,
    list_mcp_servers,
)
from onyx.db.integration_policy import list_persona_link_settings
from onyx.db.models import (
    Integration,
    IntegrationAction,
    IntegrationActionPolicy,
    Persona,
    User,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import integration_catalog
from onyx.integrations.chat_tools import build_integration_chat_tools
from onyx.integrations.kinds.mcp_server import mcp_action_specs
from onyx.integrations.models import (
    ActionSettings,
    ApprovalMode,
    EffectivePolicy,
    IntegrationActionSpec,
    McpEndpoint,
    McpServerActions,
    default_action_policy,
)
from onyx.integrations.policy import resolve_action_policies
from onyx.integrations.service import (
    load_unloaded_mcp_actions,
    refresh_actions__no_commit,
)
from onyx.server.features.integrations import admin_api
from onyx.server.features.integrations.models import (
    IntegrationUpdate,
    McpServerConfigInput,
)
from onyx.tools.models import IntegrationChatRequest, IntegrationLinkConfiguration
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.agent_sharing_helpers import (
    create_test_persona,
)
from tests.external_dependency_unit.integration_helpers import (
    DEFAULT_INPUT_SCHEMA,
    delete_integrations,
    give_access,
    link_persona,
    make_mcp_integration,
    set_policy,
    stored_action_id,
)

X = "search"
Y = "delete_all"
ALLOW = IntegrationActionPolicyValue.ALLOW
ASK = IntegrationActionPolicyValue.ASK
BLOCKED = IntegrationActionPolicyValue.BLOCKED
FETCH = "onyx.integrations.service.fetch_mcp_actions"


@pytest.fixture
def admin(make_test_user: MakeTestUser) -> User:
    return make_test_user("listing-admin", is_admin=True)


@pytest.fixture
def created(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[list[int], None, None]:
    ids: list[int] = []
    yield ids
    delete_integrations(db_session, ids)


@pytest.fixture
def agent(db_session: Session, admin: User) -> Generator[Persona, None, None]:
    persona = create_test_persona(db_session, admin)
    yield persona
    db_session.rollback()
    db_session.query(Persona).filter(Persona.id == persona.id).delete()
    db_session.commit()


def _listing(*keys: str) -> Callable[..., McpServerActions]:
    """A server whose listing gives the tools ``keys``."""

    def fetch(
        integration: Integration, _user: object, db_session: Session, **_: object
    ) -> McpServerActions:
        (server,) = list_mcp_servers(integration.id, db_session)
        return McpServerActions(
            actions=[
                IntegrationActionSpec(
                    key=key,
                    source=IntegrationActionSource.MCP,
                    display_name=key,
                    description=f"The {key} tool.",
                    read_only=None,
                    default_policy=default_action_policy(None),
                    input_schema=DEFAULT_INPUT_SCHEMA,
                    mcp_server_id=server.id,
                )
                for key in keys
            ],
            instructions=None,
            listed_server_ids=[server.id],
        )

    return fetch


def _no_answer(*_: object, **__: object) -> McpServerActions:
    raise OnyxError(OnyxErrorCode.BAD_GATEWAY, "The server did not answer.")


def _integration(
    db_session: Session,
    created: list[int],
    auth_mode: IntegrationAuthMode,
    agent: Persona,
) -> tuple[Integration, dict[str, int]]:
    """An MCP integration with the tools X and Y, an admin Blocked policy on
    Y, and an agent Allow with an argument override on each tool. Returns
    the ids of the tools by key."""
    integration, _ = make_mcp_integration(
        db_session,
        name=f"listing-{uuid4().hex[:8]}",
        tools=(X, Y),
        auth_mode=auth_mode,
    )
    created.append(integration.id)
    give_access(db_session, [integration])
    ids = {key: stored_action_id(db_session, integration.id, key) for key in (X, Y)}
    set_policy(db_session, integration.id, Y, BLOCKED)
    link_persona(
        db_session,
        agent.id,
        integration.id,
        ActionSettings(
            actions=dict.fromkeys(ids.values(), LinkValue.ALLOW),
            argument_overrides={
                action_id: {"name": "fixed"} for action_id in ids.values()
            },
        ),
    )
    return integration, ids


def _stored(db_session: Session, integration_id: int) -> dict[str, tuple[int, bool]]:
    db_session.expire_all()
    return {
        action.key: (action.id, action.available)
        for action in list_integration_actions(integration_id, db_session)
    }


def _admin_policies(db_session: Session, integration_id: int) -> dict[int | None, str]:
    return {
        action_id: policy.value
        for action_id, policy in db_session.execute(
            select(
                IntegrationActionPolicy.action_id, IntegrationActionPolicy.policy
            ).where(
                IntegrationActionPolicy.integration_id == integration_id,
                IntegrationActionPolicy.user_id.is_(None),
            )
        ).tuples()
    }


def _chat_tool_actions(
    db_session: Session, user: User, agent: Persona, integration_id: int
) -> list[int]:
    """The action ids of the chat tools that the agent gets."""
    tools = build_integration_chat_tools(
        db_session,
        user,
        IntegrationChatRequest(
            persona_id=agent.id,
            integration_links=[
                IntegrationLinkConfiguration(
                    integration_id=integration_id,
                    action_settings=list_persona_link_settings(db_session, agent.id)[
                        integration_id
                    ],
                )
            ],
            approval_mode=ApprovalMode.INTERACTIVE,
        ),
    )
    return sorted(
        tool.integration_action.action_id
        for tool in tools
        if tool.integration_action is not None
    )


def _refresh(db_session: Session, admin: User, integration_id: int) -> None:
    integration = get_integration_by_id(integration_id, db_session)
    assert integration is not None
    refresh_actions__no_commit(admin, integration, db_session)
    db_session.commit()


def _make_unavailable(db_session: Session, admin: User, integration_id: int) -> None:
    """A server change whose listing fails leaves each action unavailable."""
    with patch(FETCH, _no_answer):
        admin_api.update_integration(
            integration_id,
            IntegrationUpdate(
                config=McpServerConfigInput(
                    server_url=f"https://{uuid4().hex[:8]}.example.com/mcp"
                )
            ),
            admin,
            db_session,
        )


def test_a_members_narrower_listing_deletes_nothing(
    db_session: Session,
    admin: User,
    created: list[int],
    agent: Persona,
    make_test_user: MakeTestUser,
) -> None:
    integration, ids = _integration(
        db_session, created, IntegrationAuthMode.INDIVIDUAL, agent
    )
    _make_unavailable(db_session, admin, integration.id)
    member = make_test_user("listing-member")

    with patch(FETCH, _listing(X)):
        load_unloaded_mcp_actions(integration.id, member, db_session)

    assert _stored(db_session, integration.id) == {
        X: (ids[X], True),
        Y: (ids[Y], False),
    }
    assert _admin_policies(db_session, integration.id) == {ids[Y]: BLOCKED.value}
    assert list_persona_link_settings(db_session, agent.id)[integration.id].actions == {
        ids[X]: LinkValue.ALLOW,
        ids[Y]: LinkValue.ALLOW,
    }


@pytest.mark.parametrize(
    ("auth_mode", "kept"),
    [
        # A listing with the admin's own sign-in can see fewer tools.
        (IntegrationAuthMode.INDIVIDUAL, True),
        (IntegrationAuthMode.SHARED, False),
        (IntegrationAuthMode.NONE, False),
    ],
)
def test_an_admin_refresh_deletes_a_left_out_tool_only_from_a_shared_listing(
    db_session: Session,
    admin: User,
    created: list[int],
    agent: Persona,
    auth_mode: IntegrationAuthMode,
    kept: bool,
) -> None:
    integration, ids = _integration(db_session, created, auth_mode, agent)

    with patch(FETCH, _listing(X)):
        _refresh(db_session, admin, integration.id)

    settings = list_persona_link_settings(db_session, agent.id)[integration.id]
    if kept:
        assert _stored(db_session, integration.id) == {
            X: (ids[X], True),
            Y: (ids[Y], True),
        }
        assert _admin_policies(db_session, integration.id) == {ids[Y]: BLOCKED.value}
        assert (
            set(settings.actions)
            == set(settings.argument_overrides)
            == {
                ids[X],
                ids[Y],
            }
        )
    else:
        assert _stored(db_session, integration.id) == {X: (ids[X], True)}
        assert _admin_policies(db_session, integration.id) == {}
        assert set(settings.actions) == set(settings.argument_overrides) == {ids[X]}


def test_ids_survive_a_server_that_does_not_answer(
    db_session: Session, admin: User, created: list[int], agent: Persona
) -> None:
    integration, ids = _integration(
        db_session, created, IntegrationAuthMode.NONE, agent
    )
    before = list_persona_link_settings(db_session, agent.id)[integration.id]
    assert _chat_tool_actions(db_session, admin, agent, integration.id) == [ids[X]]

    _make_unavailable(db_session, admin, integration.id)

    assert _stored(db_session, integration.id) == {
        X: (ids[X], False),
        Y: (ids[Y], False),
    }
    assert _chat_tool_actions(db_session, admin, agent, integration.id) == []
    assert _admin_policies(db_session, integration.id) == {ids[Y]: BLOCKED.value}
    assert list_persona_link_settings(db_session, agent.id)[integration.id] == before

    with patch(FETCH, _listing(X, Y)):
        _refresh(db_session, admin, integration.id)

    assert _stored(db_session, integration.id) == {
        X: (ids[X], True),
        Y: (ids[Y], True),
    }
    assert _chat_tool_actions(db_session, admin, agent, integration.id) == [ids[X]]
    assert _admin_policies(db_session, integration.id) == {ids[Y]: BLOCKED.value}
    assert list_persona_link_settings(db_session, agent.id)[integration.id] == before


def test_a_removed_tool_takes_its_agent_setting_with_it(
    db_session: Session, admin: User, created: list[int], agent: Persona
) -> None:
    integration, ids = _integration(
        db_session, created, IntegrationAuthMode.NONE, agent
    )

    def agent_policy(action_id: int) -> EffectivePolicy:
        return resolve_action_policies(
            db_session,
            integration=integration,
            actions=list_integration_actions(integration.id, db_session),
            action_ids=[action_id],
            user_id=admin.id,
            link_settings=list_persona_link_settings(db_session, agent.id)[
                integration.id
            ],
            approval_mode=ApprovalMode.INTERACTIVE,
            chat_session_id=None,
        )[action_id]

    assert agent_policy(ids[X]) is EffectivePolicy.ALLOW

    with patch(FETCH, _listing(Y)):
        _refresh(db_session, admin, integration.id)
    with patch(FETCH, _listing(X, Y)):
        _refresh(db_session, admin, integration.id)

    stored = _stored(db_session, integration.id)
    new_x = stored[X][0]
    assert new_x != ids[X]
    assert stored[Y] == (ids[Y], True)
    settings = list_persona_link_settings(db_session, agent.id)[integration.id]
    assert set(settings.actions) == set(settings.argument_overrides) == {ids[Y]}
    assert agent_policy(new_x) is EffectivePolicy.ASK


@pytest.mark.parametrize(
    "auth_mode", [IntegrationAuthMode.INDIVIDUAL, IntegrationAuthMode.SHARED]
)
def test_a_refresh_makes_a_google_write_tool_stored_as_allow_ask(
    db_session: Session,
    admin: User,
    created: list[int],
    auth_mode: IntegrationAuthMode,
) -> None:
    """A Google write tool that an earlier rule stored as Allow asks after
    the next listing. The admin's own policy of a tool stays."""
    gmail = integration_catalog.CATALOG["google_workspace"].product("gmail")
    assert gmail is not None
    integration, server = make_mcp_integration(
        db_session,
        server_url=gmail.url,
        name=f"gmail-{uuid4().hex[:8]}",
        tools=("send_message", "draft_message", "list_messages"),
        read_only={"list_messages": True},
        auth_mode=auth_mode,
    )
    created.append(integration.id)
    db_session.execute(
        update(IntegrationAction)
        .where(IntegrationAction.integration_id == integration.id)
        .values(default_policy=ALLOW)
    )
    db_session.commit()
    set_policy(db_session, integration.id, "draft_message", ALLOW)
    draft_id = stored_action_id(db_session, integration.id, "draft_message")
    tools = [
        MCPLibTool(
            name=name,
            input_schema=DEFAULT_INPUT_SCHEMA,
            annotations=ToolAnnotations(read_only_hint=read_only),
        )
        for name, read_only in (
            ("send_message", False),
            ("draft_message", False),
            ("list_messages", True),
        )
    ]

    def fetch(*_: object, **__: object) -> McpServerActions:
        return McpServerActions(
            actions=mcp_action_specs(
                tools,
                McpEndpoint(
                    mcp_server_id=server.id,
                    name=gmail.name,
                    url=gmail.url,
                    transport=None,
                ),
            ),
            instructions=None,
            listed_server_ids=[server.id],
        )

    with patch(FETCH, fetch):
        _refresh(db_session, admin, integration.id)

    db_session.expire_all()
    assert {
        action.key: action.default_policy
        for action in list_integration_actions(integration.id, db_session)
    } == {"send_message": ASK, "draft_message": ASK, "list_messages": ALLOW}
    assert _admin_policies(db_session, integration.id) == {draft_id: ALLOW.value}
