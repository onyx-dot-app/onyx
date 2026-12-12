"""Chat tool construction on the integration tables: which integrations an
agent can use, what a policy does to each action, the approval scope of an
Ask action, the credential of each call, and bot and eval runs."""

from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.auth.users import get_anonymous_user
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.context.search.models import PersonaSearchInfo
from onyx.db.enums import (
    ExternalAppType,
    IntegrationActionPolicyValue,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    PluginInstallationPolicy,
)
from onyx.db.integration_access import (
    load_user_integration_states,
    set_integration_preferences__no_commit,
)
from onyx.db.integration_connection import (
    get_connection_by_id,
    mark_connection_needs_reconnect__no_commit,
)
from onyx.db.models import (
    Integration,
    Integration__User,
    User,
    UserIntegrationPreference,
)
from onyx.integrations.access import turn_on_after_connect__no_commit
from onyx.integrations.chat_tools import (
    _integration_tools,
    build_integration_chat_tools,
)
from onyx.integrations.connection_models import ConnectionSecret
from onyx.integrations.models import ActionSettings, ApprovalMode, IntegrationConfig
from onyx.integrations.policy import unchosen_chat_integrations
from onyx.integrations.registry import get_kind_handler
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.interfaces import LLM
from onyx.llm.models import ToolResult
from onyx.tools.interface import Tool
from onyx.tools.models import (
    CustomToolCallSummary,
    IntegrationChatRequest,
    IntegrationEntry,
    IntegrationLinkConfiguration,
    PersonaToolConfiguration,
    ToolApprovalScope,
    ToolContext,
    ToolOptions,
)
from onyx.tools.tool_constructor import CustomToolConfig, construct_tools
from onyx.tools.tool_implementations.api_app.rest_tool import RestTool
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_app_integration,
    make_mcp_integration,
    make_openapi_integration,
    set_policy,
    stored_action_id,
    turn_off_integrations,
)
from tests.external_dependency_unit.integrations.conftest import add_connection
from tests.external_dependency_unit.integrations.test_list_query_counts import (
    _query_count,
)

AGENT_ID = 7
ALLOW = IntegrationActionPolicyValue.ALLOW
BLOCKED = IntegrationActionPolicyValue.BLOCKED


@pytest.mark.parametrize("kind", ["api", "mcp"])
def test_chat_tool_query_count_is_constant(
    db_session: Session, user: User, integration_ids: list[int], kind: str
) -> None:
    links: list[IntegrationLinkConfiguration] = []
    counts: list[int] = []
    expected_configs: dict[int, IntegrationConfig] = {}
    actual_configs: dict[int, IntegrationConfig | None] = {}
    for size in (3, 10):
        for _ in range(len(links), size):
            factory = _openapi if kind == "api" else _mcp
            integration = factory(
                db_session,
                integration_ids,
                auth_mode=IntegrationAuthMode.SHARED,
                auth_method=IntegrationAuthMethod.API_KEY,
                header_template={"Authorization": "Bearer {api_key}"},
            )
            add_connection(
                db_session,
                integration,
                None,
                ConnectionSecret(fields={"api_key": "shared-key"}),
            )
            _access(db_session, [integration])
            expected_configs[integration.id] = get_kind_handler(
                integration.kind
            ).load_config(integration, db_session)
            links.append(
                IntegrationLinkConfiguration(
                    integration_id=integration.id, action_settings=ActionSettings()
                )
            )
        request = IntegrationChatRequest(
            persona_id=AGENT_ID,
            integration_links=links,
            approval_mode=ApprovalMode.INTERACTIVE,
            chat_session_id=uuid4(),
        )

        def read(
            expected: int = size, request: IntegrationChatRequest = request
        ) -> None:
            with patch(
                "onyx.integrations.chat_tools._integration_tools",
                wraps=_integration_tools,
            ) as build:
                tools = build_integration_chat_tools(db_session, user, request)
            assert len(tools) == expected * 2
            assert len(build.call_args_list) == expected
            for call in build.call_args_list:
                actual_configs[call.args[1].id] = call.kwargs.get("config")

        counts.append(_query_count(db_session, [user], read))
    assert counts[0] == counts[1], counts
    assert actual_configs == expected_configs


def test_chat_tools_without_linked_integrations(
    db_session: Session, user: User
) -> None:
    assert (
        build_integration_chat_tools(
            db_session,
            user,
            IntegrationChatRequest(
                persona_id=AGENT_ID,
                integration_links=[],
                approval_mode=ApprovalMode.INTERACTIVE,
            ),
        )
        == []
    )


ORDERS_SPEC: dict[str, Any] = {
    "openapi": "3.0.0",
    "info": {"title": "Orders", "description": "Orders", "version": "1"},
    "servers": [{"url": "https://orders.example.com"}],
    "paths": {
        "/orders": {
            "get": {"operationId": "listOrders", "summary": "List orders"},
            "post": {"operationId": "createOrder", "summary": "Create an order"},
        }
    },
}


@pytest.fixture(autouse=True)
def _no_document_index() -> Generator[None, None, None]:
    with (
        patch("onyx.tools.tool_constructor.get_current_search_settings"),
        patch("onyx.tools.tool_constructor.get_default_document_index"),
    ):
        yield


@pytest.fixture
def integration_ids(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[list[int], None, None]:
    created: list[int] = []
    try:
        yield created
    finally:
        delete_integrations(db_session, created)


@pytest.fixture
def user(make_test_user: MakeTestUser) -> User:
    return make_test_user("chat_integration_tools")


def _mcp(db_session: Session, created: list[int], **kwargs: Any) -> Integration:
    integration, _ = make_mcp_integration(
        db_session,
        server_url="https://mcp.example.com/mcp",
        name="crm",
        tools=kwargs.pop("tools", ("search", "update")),
        read_only=kwargs.pop("read_only", {"search": True}),
        **kwargs,
    )
    created.append(integration.id)
    return integration


def _openapi(db_session: Session, created: list[int], **kwargs: Any) -> Integration:
    integration, _ = make_openapi_integration(
        db_session, openapi_schema=ORDERS_SPEC, **kwargs
    )
    created.append(integration.id)
    return integration


def _access(
    db_session: Session,
    integrations: list[Integration],
    policy: PluginInstallationPolicy = PluginInstallationPolicy.DEFAULT,
) -> None:
    give_access(db_session, integrations, published=True, installation_policy=policy)


def _configuration(
    links: dict[int, dict[str, Any]], persona_id: int = AGENT_ID
) -> PersonaToolConfiguration:
    return PersonaToolConfiguration(
        persona_id=persona_id,
        persona_name="Agent",
        tools=[],
        search=PersonaSearchInfo(
            document_set_names=[],
            search_start_date=None,
            attached_document_ids=[],
            hierarchy_node_ids=[],
        ),
        integration_links=[
            IntegrationLinkConfiguration(
                integration_id=integration_id,
                action_settings=ActionSettings.model_validate(settings),
            )
            for integration_id, settings in links.items()
        ],
    )


def _build(
    db_session: Session,
    user: User,
    configuration: PersonaToolConfiguration,
    mode: ApprovalMode = ApprovalMode.INTERACTIVE,
    chat_session_id: UUID | None = None,
    tool_options: ToolOptions | None = None,
) -> dict[str, Tool]:
    tools = construct_tools(
        configuration=configuration,
        user=user,
        llm=MagicMock(spec=LLM),
        enable_memory_tool=False,
        db_session=db_session,
        custom_tool_config=CustomToolConfig(chat_session_id=chat_session_id),
        approval_mode=mode,
        tool_options=tool_options,
    )
    return {tool.name: tool for tool in tools}


def test_an_agent_offers_the_mcp_and_openapi_actions_of_its_integrations(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    mcp = _mcp(db_session, integration_ids)
    api = _openapi(db_session, integration_ids)
    _access(db_session, [mcp, api])

    tools = _build(db_session, user, _configuration({mcp.id: {}, api.id: {}}))

    assert set(tools) == {
        f"mcp__{mcp.id}__crm__search",
        f"mcp__{mcp.id}__crm__update",
        f"custom__{api.id}__listOrders",
        f"custom__{api.id}__createOrder",
    }
    assert all(tool.id is None for tool in tools.values())
    assert isinstance(tools[f"mcp__{mcp.id}__crm__search"], MCPTool)
    assert isinstance(tools[f"custom__{api.id}__listOrders"], RestTool)
    # Read-only and GET run; each other action asks, keyed by the integration.
    approvals = {name: tool.approval for name, tool in tools.items()}
    assert approvals == {
        f"mcp__{mcp.id}__crm__search": None,
        f"mcp__{mcp.id}__crm__update": ToolApprovalScope(
            integration_id=mcp.id,
            integration_action_id=stored_action_id(db_session, mcp.id, "update"),
        ),
        f"custom__{api.id}__listOrders": None,
        f"custom__{api.id}__createOrder": ToolApprovalScope(
            integration_id=api.id,
            integration_action_id=stored_action_id(db_session, api.id, "createOrder"),
            read_only=False,
        ),
    }


def test_blocked_by_the_agent_or_the_admin_is_not_offered(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    mcp = _mcp(db_session, integration_ids, tools=("search", "update", "delete"))
    _access(db_session, [mcp])
    set_policy(db_session, mcp.id, "delete", BLOCKED)

    tools = _build(
        db_session,
        user,
        _configuration(
            {
                mcp.id: {
                    "actions": {
                        stored_action_id(db_session, mcp.id, "update"): "blocked"
                    }
                }
            }
        ),
    )

    assert set(tools) == {f"mcp__{mcp.id}__crm__search"}


def test_an_agent_default_of_blocked_offers_only_listed_actions(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    """The shape the migration writes for an agent with some MCP tools."""
    mcp = _mcp(db_session, integration_ids, tools=("search", "update", "delete"))
    _access(db_session, [mcp])

    tools = _build(
        db_session,
        user,
        _configuration(
            {
                mcp.id: {
                    "default": "blocked",
                    "actions": {
                        stored_action_id(db_session, mcp.id, "update"): "inherit"
                    },
                }
            }
        ),
    )

    assert set(tools) == {f"mcp__{mcp.id}__crm__update"}


def test_the_user_token_wins_over_a_literal_authorization_header(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    """A migrated OpenAPI tool keeps its static headers as literal template
    values. The user's token replaced a static Authorization header before."""
    literal = _openapi(
        db_session,
        integration_ids,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        header_template={"Authorization": "Bearer static", "X-Team": "blue"},
    )
    templated = _openapi(
        db_session,
        integration_ids,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        header_template={"Authorization": "token {access_token}"},
    )
    for integration in (literal, templated):
        add_connection(
            db_session, integration, user.id, ConnectionSecret(access_token="mine")
        )
    _access(db_session, [literal, templated])

    tools = _build(db_session, user, _configuration({literal.id: {}, templated.id: {}}))

    literal_tool = tools[f"custom__{literal.id}__listOrders"]
    templated_tool = tools[f"custom__{templated.id}__listOrders"]
    assert isinstance(literal_tool, RestTool)
    assert isinstance(templated_tool, RestTool)
    assert literal_tool.headers == {"Authorization": "Bearer mine", "X-Team": "blue"}
    assert templated_tool.headers == {"Authorization": "token mine"}


def test_an_integration_with_no_usable_credential_offers_no_action(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    individual = _mcp(
        db_session,
        integration_ids,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Key": "{api_key}"},
    )
    shared = _openapi(
        db_session,
        integration_ids,
        auth_mode=IntegrationAuthMode.SHARED,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Key": "{api_key}"},
    )
    _access(db_session, [individual, shared])
    configuration = _configuration({individual.id: {}, shared.id: {}})

    # Each gives only the tool that asks the user to connect.
    assert set(_build(db_session, user, configuration)) == {
        f"app__{individual.id}__connect",
        f"app__{shared.id}__connect",
    }

    add_connection(
        db_session, individual, user.id, ConnectionSecret(fields={"api_key": "mine"})
    )
    add_connection(
        db_session, shared, None, ConnectionSecret(fields={"api_key": "org"})
    )
    tools = _build(db_session, user, configuration)

    assert len(tools) == 4
    orders = tools[f"custom__{shared.id}__listOrders"]
    assert isinstance(orders, RestTool)
    assert orders.headers == {"X-Key": "org"}


def test_the_default_agent_asks_to_connect_an_integration_the_user_did_not_choose(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    def individual() -> Integration:
        return _mcp(
            db_session,
            integration_ids,
            auth_mode=IntegrationAuthMode.INDIVIDUAL,
            auth_method=IntegrationAuthMethod.API_KEY,
            header_template={"X-Key": "{api_key}"},
        )

    unchosen, signed_in, turned_off = individual(), individual(), individual()
    # Only an admin connects a shared account.
    shared = _openapi(
        db_session,
        integration_ids,
        auth_mode=IntegrationAuthMode.SHARED,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Key": "{api_key}"},
    )
    add_connection(
        db_session, signed_in, user.id, ConnectionSecret(fields={"api_key": "mine"})
    )
    _access(
        db_session,
        [unchosen, signed_in, turned_off, shared],
        PluginInstallationPolicy.AVAILABLE,
    )
    turn_off_integrations(db_session, user.id, [turned_off])
    db_session.flush()
    default_agent = _configuration({}, persona_id=DEFAULT_PERSONA_ID)
    own = {unchosen.id, signed_in.id, turned_off.id, shared.id}

    def integration_tools(
        configuration: PersonaToolConfiguration,
        tool_options: ToolOptions | None = None,
    ) -> set[str]:
        tools = _build(db_session, user, configuration, tool_options=tool_options)
        # The database can hold integrations of other tests.
        return {
            name
            for name in tools
            if any(f"__{integration_id}__" in name for integration_id in own)
        }

    assert integration_tools(default_agent) == {f"app__{unchosen.id}__connect"}
    # Another agent uses only its links.
    assert integration_tools(_configuration({})) == set()
    # An allow-list of the chat leaves out what it does not name.
    assert integration_tools(default_agent, ToolOptions(allowed=[])) == set()
    # So does one that keeps none of the integration's actions.
    no_action = ToolOptions(
        allowed=[IntegrationEntry(integration_id=unchosen.id, action_ids=[])]
    )
    assert integration_tools(default_agent, no_action) == set()
    # So does a link of the agent that blocks each action.
    blocked = _configuration(
        {unchosen.id: {"default": "blocked"}}, persona_id=DEFAULT_PERSONA_ID
    )
    assert integration_tools(blocked) == set()
    # The turn does not resolve a credential that the user cannot connect.
    assert own & set(
        unchosen_chat_integrations(db_session, user.id, DEFAULT_PERSONA_ID, None)
    ) == {unchosen.id, signed_in.id}
    # A write that keeps a saved choice does not turn the integration on.
    set_integration_preferences__no_commit(
        user.id, [turned_off.id], True, db_session, keep_saved=True
    )
    db_session.flush()

    def turned_on(integration: Integration) -> bool:
        [state] = load_user_integration_states([user.id], db_session, [integration.id])
        return state.turned_on

    add_connection(
        db_session, unchosen, user.id, ConnectionSecret(fields={"api_key": "mine"})
    )
    chat_session_id = uuid4()
    # A sign-in from another agent, or for an integration that the user
    # turned off, changes no choice.
    turn_on_after_connect__no_commit(
        user, unchosen.id, AGENT_ID, chat_session_id, db_session
    )
    turn_on_after_connect__no_commit(
        user, turned_off.id, DEFAULT_PERSONA_ID, chat_session_id, db_session
    )
    db_session.flush()
    assert not turned_on(unchosen)
    assert not turned_on(turned_off)

    # The sign-in from the chat that asked turns the integration on.
    turn_on_after_connect__no_commit(
        user, unchosen.id, DEFAULT_PERSONA_ID, chat_session_id, db_session
    )
    db_session.flush()
    assert turned_on(unchosen)
    connected_tools = integration_tools(default_agent)
    assert connected_tools
    assert all(name.startswith(f"mcp__{unchosen.id}__") for name in connected_tools)


def test_an_mcp_server_with_no_loaded_actions_asks_the_user_to_connect(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    server = _mcp(
        db_session,
        integration_ids,
        tools=(),
        read_only={},
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Key": "{api_key}"},
    )
    _access(db_session, [server])

    assert set(_build(db_session, user, _configuration({server.id: {}}))) == {
        f"app__{server.id}__connect"
    }
    # A Blocked default would block every action that a sign-in loads.
    blocked = _configuration({server.id: {"default": "blocked"}})
    assert _build(db_session, user, blocked) == {}


def test_each_user_calls_with_their_own_key_and_everyone_with_the_org_key(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
) -> None:
    """A personal key goes only with the calls of its user; a user with no
    key gets the connect tool, never another user's key. The organization
    key goes with every user's calls."""
    personal = _openapi(
        db_session,
        integration_ids,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Key": "{api_key}"},
    )
    shared = _openapi(
        db_session,
        integration_ids,
        auth_mode=IntegrationAuthMode.SHARED,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Key": "{api_key}"},
    )
    _access(db_session, [personal, shared])
    alice, bob, carol = (make_test_user(name) for name in ("alice", "bob", "carol"))
    for owner, key in ((alice, "alice-key"), (bob, "bob-key")):
        add_connection(
            db_session, personal, owner.id, ConnectionSecret(fields={"api_key": key})
        )
    add_connection(
        db_session, shared, None, ConnectionSecret(fields={"api_key": "org-key"})
    )
    configuration = _configuration({personal.id: {}, shared.id: {}})

    def keys(user: User) -> dict[str, str | None]:
        tools = _build(db_session, user, configuration)
        sent: dict[str, str | None] = {}
        for integration in (personal, shared):
            tool = tools.get(f"custom__{integration.id}__listOrders")
            sent[integration.name] = (
                tool.headers.get("X-Key") if isinstance(tool, RestTool) else None
            )
        if sent[personal.name] is None:
            assert f"app__{personal.id}__connect" in tools
        return sent

    assert keys(alice) == {personal.name: "alice-key", shared.name: "org-key"}
    assert keys(bob) == {personal.name: "bob-key", shared.name: "org-key"}
    assert keys(carol) == {personal.name: None, shared.name: "org-key"}


def test_a_rest_tool_that_gets_401_marks_its_connection(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    rest = _openapi(
        db_session,
        integration_ids,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Key": "{api_key}"},
    )
    _access(db_session, [rest])
    connection = add_connection(
        db_session, rest, user.id, ConnectionSecret(fields={"api_key": "revoked"})
    )
    tool = _build(db_session, user, _configuration({rest.id: {}}))[
        f"custom__{rest.id}__listOrders"
    ]
    rejected = MagicMock()
    rejected.is_redirect = False
    rejected.status_code = 401
    rejected.headers = {"Content-Type": "application/json"}
    rejected.raw.read1.side_effect = [b"{}", b""]

    with patch(
        "onyx.tools.tool_implementations.http_request.ssrf_safe_request",
        return_value=rejected,
    ):
        tool.run(
            ToolInvocation(
                call_id="orders",
                arguments={},
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            ToolContext(),
        )

    db_session.expire_all()
    stored = get_connection_by_id(db_session, connection.id)
    assert stored is not None
    assert stored.status is IntegrationConnectionStatus.NEEDS_RECONNECT


def test_an_integration_with_no_access_gives_no_actions(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    mcp = _mcp(db_session, integration_ids)
    _access(db_session, [mcp], PluginInstallationPolicy.NOT_AVAILABLE)

    assert _build(db_session, user, _configuration({mcp.id: {}})) == {}


def test_an_agent_integration_the_user_turned_off_still_gives_its_actions(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    """The on/off choice applies only to the default agent."""
    mcp = _mcp(db_session, integration_ids)
    _access(db_session, [mcp], PluginInstallationPolicy.AVAILABLE)

    assert len(_build(db_session, user, _configuration({mcp.id: {}}))) == 2


def test_ask_actions_follow_the_approval_mode(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    api = _openapi(db_session, integration_ids)
    _access(db_session, [api])
    configuration = _configuration({api.id: {}})
    create = f"custom__{api.id}__createOrder"

    interactive = _build(db_session, user, configuration)
    no_approver = _build(db_session, user, configuration, ApprovalMode.NO_APPROVER)
    evals = _build(db_session, user, configuration, ApprovalMode.RUN_WITHOUT_ASKING)

    assert interactive[create].approval == ToolApprovalScope(
        integration_id=api.id,
        integration_action_id=stored_action_id(db_session, api.id, "createOrder"),
        read_only=False,
    )
    assert create not in no_approver
    assert evals[create].approval is None


def test_a_preset_app_gives_a_tool_for_each_action_and_a_request_tool(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    app, _ = make_app_integration(
        db_session,
        app_type=ExternalAppType.LINEAR,
        upstream_url_patterns=[r"https://api\.linear\.app/.*"],
    )
    integration_ids.append(app.id)
    _access(db_session, [app])
    read = f"app__{app.id}__linear_issues_read"
    create = f"app__{app.id}__linear_issues_create"
    request = f"app__{app.id}__request"
    configuration = _configuration({app.id: {"default": "allow"}})
    set_policy(
        db_session,
        app.id,
        "unspecified",
        IntegrationActionPolicyValue.ALLOW,
        user_id=user.id,
    )

    interactive = _build(db_session, user, configuration)
    no_approver = _build(db_session, user, configuration, ApprovalMode.NO_APPROVER)
    evals = _build(db_session, user, configuration, ApprovalMode.RUN_WITHOUT_ASKING)
    blocked = _build(
        db_session,
        user,
        _configuration(
            {
                app.id: {
                    "actions": {
                        stored_action_id(
                            db_session, app.id, "linear.issues.create"
                        ): "blocked"
                    }
                }
            }
        ),
    )

    assert interactive[read].approval is None
    assert interactive[create].approval is None
    assert interactive[request].approval == ToolApprovalScope(
        integration_id=app.id,
        integration_action_id=stored_action_id(db_session, app.id, "unspecified"),
    )
    assert request not in no_approver and read in no_approver
    assert request not in evals and create in evals
    assert create not in blocked and read in blocked


def test_an_app_with_no_sign_in_gives_one_tool_that_asks_the_user_to_connect(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    def app(
        mode: IntegrationAuthMode,
        app_type: ExternalAppType = ExternalAppType.LINEAR,
    ) -> Integration:
        integration, _ = make_app_integration(
            db_session,
            app_type=app_type,
            upstream_url_patterns=[r"https://api\.linear\.app/.*"],
            auth_mode=mode,
            auth_method=IntegrationAuthMethod.API_KEY,
            header_template={"Authorization": "Bearer {api_key}"},
        )
        integration_ids.append(integration.id)
        return integration

    # The user can connect the first app. Only an admin can set up the second
    # or fix the rejected organization key of the third.
    personal = app(IntegrationAuthMode.INDIVIDUAL)
    shared = app(IntegrationAuthMode.SHARED)
    rejected = app(IntegrationAuthMode.SHARED)
    mark_connection_needs_reconnect__no_commit(
        db_session,
        add_connection(
            db_session, rejected, None, ConnectionSecret(fields={"api_key": "old"})
        ),
        "The API key was rejected.",
    )
    db_session.commit()
    rest = _openapi(
        db_session,
        integration_ids,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"Authorization": "Bearer {api_key}"},
    )
    url_glob = app(IntegrationAuthMode.INDIVIDUAL, ExternalAppType.CUSTOM)
    _access(db_session, [personal, shared, rejected, rest, url_glob])

    tools = _build(
        db_session,
        user,
        _configuration(
            {
                personal.id: {},
                shared.id: {},
                rejected.id: {},
                rest.id: {},
                url_glob.id: {},
            }
        ),
    )
    blocked = _build(
        db_session, user, _configuration({personal.id: {"default": "blocked"}})
    )
    # An agent that blocks by default but allows one action keeps the connect tool.
    one_open = _build(
        db_session,
        user,
        _configuration(
            {
                rest.id: {
                    "default": "blocked",
                    "actions": {
                        stored_action_id(db_session, rest.id, "listOrders"): "allow"
                    },
                }
            }
        ),
    )

    assert set(tools) == {
        f"app__{personal.id}__connect",
        f"app__{shared.id}__connect",
        f"app__{rejected.id}__connect",
        f"app__{rest.id}__connect",
    }
    assert blocked == {}
    assert set(one_open) == {f"app__{rest.id}__connect"}
    for integration, user_can_connect in (
        (personal, True),
        (shared, False),
        (rejected, False),
        (rest, True),
    ):
        result = tools[f"app__{integration.id}__connect"].run(
            ToolInvocation(
                call_id="connect",
                arguments={},
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            ToolContext(),
        )
        assert isinstance(result, ToolResult)
        assert isinstance(result.details, CustomToolCallSummary)
        assert result.details.integration_id == integration.id
        assert result.details.error is not None
        # The chat shows the connect card only when the user can sign in.
        assert result.details.error.is_auth_error is user_can_connect
        assert ("an admin" in result.content) is not user_can_connect

    # An admin who blocks every action also hides the connect tool.
    set_policy(db_session, rest.id, None, BLOCKED)
    assert _build(db_session, user, _configuration({rest.id: {}})) == {}


def test_a_new_openapi_operation_asks_while_a_migrated_one_runs(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    """The U1 migration writes an admin default allow row for each OpenAPI
    tool that exists at the upgrade. An integration made after it has none."""
    migrated = _openapi(db_session, integration_ids)
    set_policy(db_session, migrated.id, None, ALLOW)
    new = _openapi(db_session, integration_ids)
    _access(db_session, [migrated, new])

    tools = _build(db_session, user, _configuration({migrated.id: {}, new.id: {}}))

    assert tools[f"custom__{migrated.id}__createOrder"].approval is None
    assert tools[f"custom__{new.id}__createOrder"].approval == ToolApprovalScope(
        integration_id=new.id,
        integration_action_id=stored_action_id(db_session, new.id, "createOrder"),
        read_only=False,
    )


def test_a_slack_channel_run_uses_shared_sign_in_and_the_bot_freeze(
    db_session: Session, integration_ids: list[int]
) -> None:
    """A Slack channel runs as the anonymous user with no approver: it offers
    no integration with individual sign-in, and an Ask action only when the
    agent sets it to Allow."""
    anonymous = get_anonymous_user()
    shared = _mcp(db_session, integration_ids, tools=("search", "update", "delete"))
    individual = _openapi(
        db_session,
        integration_ids,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Key": "{api_key}"},
    )
    _access(db_session, [shared, individual])

    tools = _build(
        db_session,
        anonymous,
        _configuration(
            {
                shared.id: {
                    "actions": {
                        stored_action_id(db_session, shared.id, "update"): "allow"
                    }
                },
                individual.id: {
                    "actions": {
                        stored_action_id(
                            db_session, individual.id, "createOrder"
                        ): "allow"
                    }
                },
            }
        ),
        ApprovalMode.NO_APPROVER,
    )

    assert set(tools) == {
        f"mcp__{shared.id}__crm__search",
        f"mcp__{shared.id}__crm__update",
    }
    assert all(tool.approval is None for tool in tools.values())


def test_a_share_of_the_integration_gives_its_actions_on_an_agent(
    db_session: Session,
    user: User,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
) -> None:
    """On an agent that links a private integration, a user with a share of
    the integration gets its actions. A user of the same agent with no access
    gets none: the agent gives no access."""
    owner = make_test_user("chat_share_owner")
    no_access = make_test_user("chat_share_no_access")
    mcp = _mcp(db_session, integration_ids)
    give_access(db_session, [mcp], published=False, owner_user_id=owner.id)
    db_session.add(Integration__User(integration_id=mcp.id, user_id=user.id))
    db_session.commit()
    configuration = _configuration({mcp.id: {}})

    def actions(member: User, on: PersonaToolConfiguration) -> set[str]:
        return {
            name for name in _build(db_session, member, on) if f"__{mcp.id}__" in name
        }

    assert actions(user, configuration) == {
        f"mcp__{mcp.id}__crm__search",
        f"mcp__{mcp.id}__crm__update",
    }
    assert actions(no_access, configuration) == set()
    # The share gives Available, which is off on the default agent until the
    # user turns it on.
    assert actions(user, _configuration({}, persona_id=DEFAULT_PERSONA_ID)) == set()


def test_an_anonymous_user_gets_only_organization_integrations(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
) -> None:
    owner = make_test_user("anonymous_private_owner")
    mcp = _mcp(db_session, integration_ids)
    give_access(db_session, [mcp], published=False, owner_user_id=owner.id)

    assert _build(db_session, get_anonymous_user(), _configuration({mcp.id: {}})) == {}


def test_the_default_agent_uses_the_integrations_that_are_on(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    on = _mcp(db_session, integration_ids)
    off = _openapi(db_session, integration_ids)
    available = _openapi(db_session, integration_ids)
    _access(db_session, [on])
    _access(db_session, [off])
    _access(db_session, [available], PluginInstallationPolicy.AVAILABLE)
    db_session.add(
        UserIntegrationPreference(user_id=user.id, integration_id=off.id, enabled=False)
    )
    db_session.commit()

    tools = _build(
        db_session,
        user,
        _configuration(
            {
                on.id: {
                    "actions": {
                        stored_action_id(db_session, on.id, "update"): "blocked"
                    }
                }
            },
            persona_id=DEFAULT_PERSONA_ID,
        ),
    )

    ours = {name for name in tools if f"__{on.id}__" in name}
    assert ours == {f"mcp__{on.id}__crm__search"}
    assert not any(f"__{off.id}__" in name for name in tools)
    assert not any(f"__{available.id}__" in name for name in tools)


def test_tool_options_cannot_drop_a_blocked_agent_link(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    mcp = _mcp(db_session, integration_ids)
    _access(db_session, [mcp])

    tools = _build(
        db_session,
        user,
        _configuration(
            {
                mcp.id: {
                    "actions": {
                        stored_action_id(db_session, mcp.id, "update"): "blocked"
                    }
                }
            }
        ),
        tool_options=ToolOptions(
            allowed=[
                IntegrationEntry(
                    integration_id=mcp.id,
                    action_ids=[stored_action_id(db_session, mcp.id, "update")],
                )
            ]
        ),
    )

    assert not any(f"__{mcp.id}__" in name for name in tools)


def test_tool_options_cannot_drop_a_required_integration(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    """A member cannot turn a Required integration off, so tool options that leave
    it out still give its actions."""
    required = _mcp(db_session, integration_ids)
    other = _openapi(db_session, integration_ids)
    _access(db_session, [required], PluginInstallationPolicy.REQUIRED)
    _access(db_session, [other])

    tools = _build(
        db_session,
        user,
        _configuration({required.id: {}, other.id: {}}),
        tool_options=ToolOptions(allowed=[IntegrationEntry(integration_id=other.id)]),
    )

    assert any(f"__{required.id}__" in name for name in tools)
    assert any(f"__{other.id}__" in name for name in tools)


def test_an_onyx_login_integration_sends_the_login_token(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    api = _openapi(
        db_session,
        integration_ids,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.ONYX_LOGIN,
    )
    _access(db_session, [api])
    configuration = _configuration({api.id: {}})

    login_account = patch(
        "onyx.integrations.connections._live_login_account", return_value=MagicMock()
    )
    with (
        login_account,
        patch(
            "onyx.integrations.connections._fresh_onyx_login_account",
            return_value=None,
        ),
    ):
        assert set(_build(db_session, user, configuration)) == {
            f"app__{api.id}__connect"
        }
    with (
        login_account,
        patch(
            "onyx.integrations.connections._fresh_onyx_login_account",
            return_value=MagicMock(access_token="login-token", expires_at=None),
        ),
    ):
        tools = _build(db_session, user, configuration)

    orders = tools[f"custom__{api.id}__listOrders"]
    assert isinstance(orders, RestTool)
    assert orders.headers == {"Authorization": "Bearer login-token"}
