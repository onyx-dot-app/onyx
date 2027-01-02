"""Chat tool construction on the integration tables: which integrations an
agent can use, what a policy does to each action, the approval scope of an
Ask action, the credential of each call, and bot and eval runs."""

import threading
from collections.abc import Collection, Generator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.auth.oauth_refresher import _back_off_refresh
from onyx.auth.users import get_anonymous_user
from onyx.cache.factory import get_cache_backend
from onyx.chat.mention_models import IntegrationMention
from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType
from onyx.context.search.models import PersonaSearchInfo
from onyx.db.chat import create_chat_session
from onyx.db.enums import (
    IntegrationActionPolicyValue,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationConnectionStatus,
    IntegrationOAuthProviderMode,
    PluginInstallationPolicy,
)
from onyx.db.integration_access import (
    load_user_integration_states,
)
from onyx.db.integration_connection import (
    get_connection_by_id,
    mark_connection_needs_reconnect__no_commit,
)
from onyx.db.models import (
    ChatMessage,
    Integration,
    Integration__User,
    User,
    UserIntegrationPreference,
)
from onyx.db.question_request import create_question_request__no_commit
from onyx.db.skill import list_chat_skills
from onyx.integrations.access import (
    mentionable_integrations,
    turn_on_after_connect__no_commit,
)
from onyx.integrations.chat_tools import (
    _integration_tools,
    build_integration_chat_tools,
    chat_apps,
)
from onyx.integrations.connection_models import (
    ConnectionSecret,
    read_connection_secret,
)
from onyx.integrations.directory import directory_entries
from onyx.integrations.keep_alive import (
    _ATTEMPT_KEY_PREFIX,
    MAX_RENEWAL_THREADS,
    _stopping,
    finish_renewals,
    renew_idle_in_background,
    renewal_work,
)
from onyx.integrations.models import (
    ActionSettings,
    ApprovalMode,
    ChatApps,
    DirectoryEntry,
    DirectoryState,
    IntegrationConfig,
)
from onyx.integrations.policy import card_chat_integrations
from onyx.integrations.registry import get_kind_handler
from onyx.integrations.service import save_connection_fields__no_commit
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.interfaces import LLM
from onyx.llm.models import ToolResult
from onyx.skills.built_in import skills_for_tools
from onyx.tools.constants import SEARCH_PLUGINS_TOOL_NAME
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
from onyx.tools.tool_implementations.connectors.connector_tools import (
    SEARCH_MCP_REGISTRY_TOOL_NAME,
    ConnectorTurn,
)
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from onyx.tools.tool_implementations.question.models import (
    CONNECT_QUESTION_ID,
    ConnectTarget,
    ToolQuestion,
    ToolQuestionOption,
)
from onyx.tools.tool_name import model_tool_name
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_mcp_integration,
    make_openapi_integration,
    set_policy,
    stored_action_id,
    turn_off_integrations,
)
from tests.external_dependency_unit.integrations.conftest import (
    FakeTokenEndpoint,
    add_connection,
    expired,
    new_oauth_client,
)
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
        name=f"crm-{uuid4().hex[:6]}",
        tools=kwargs.pop("tools", ("search", "update")),
        read_only=kwargs.pop("read_only", {"search": True}),
        **kwargs,
    )
    created.append(integration.id)
    return integration


def _tool(integration: Integration, name: str) -> str:
    """The name that the model calls a tool of the integration by."""
    return model_tool_name(integration.name, name)


def _ref(db_session: Session, integration: Integration, tool: str) -> int:
    """The action id of a tool of the integration, which settings and
    approvals name."""
    return stored_action_id(db_session, integration.id, tool)


def _openapi(db_session: Session, created: list[int], **kwargs: Any) -> Integration:
    integration, _ = make_openapi_integration(
        db_session, openapi_schema=ORDERS_SPEC, **kwargs
    )
    created.append(integration.id)
    return integration


def _access(
    db_session: Session,
    integrations: list[Integration],
    policy: PluginInstallationPolicy = PluginInstallationPolicy.AVAILABLE,
) -> None:
    give_access(db_session, integrations, for_everyone=True, installation_policy=policy)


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
        read_memories=False,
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
        _tool(mcp, "search"),
        _tool(mcp, "update"),
        _tool(api, "listOrders"),
        _tool(api, "createOrder"),
    }
    assert all(tool.id is None for tool in tools.values())
    assert isinstance(tools[_tool(mcp, "search")], MCPTool)
    assert isinstance(tools[_tool(api, "listOrders")], RestTool)
    # Read-only and GET run; each other action asks, keyed by the integration.
    approvals = {name: tool.approval for name, tool in tools.items()}
    assert approvals == {
        _tool(mcp, "search"): None,
        _tool(mcp, "update"): ToolApprovalScope(
            integration_id=mcp.id,
            integration_action_id=stored_action_id(db_session, mcp.id, "update"),
        ),
        _tool(api, "listOrders"): None,
        _tool(api, "createOrder"): ToolApprovalScope(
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
    set_policy(db_session, mcp.id, _ref(db_session, mcp, "delete"), BLOCKED)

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

    assert set(tools) == {_tool(mcp, "search")}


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

    assert set(tools) == {_tool(mcp, "update")}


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

    literal_tool = tools[_tool(literal, "listOrders")]
    templated_tool = tools[_tool(templated, "listOrders")]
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

    # An interactive chat finds them with its connector functions.
    assert _build(db_session, user, configuration) == {}

    add_connection(
        db_session, individual, user.id, ConnectionSecret(fields={"api_key": "mine"})
    )
    add_connection(
        db_session, shared, None, ConnectionSecret(fields={"api_key": "org"})
    )
    tools = _build(db_session, user, configuration)

    assert len(tools) == 4
    orders = tools[_tool(shared, "listOrders")]
    assert isinstance(orders, RestTool)
    assert orders.headers == {"X-Key": "org"}


def test_the_default_agent_uses_an_integration_once_its_card_connects_it(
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
    own = [unchosen, signed_in, turned_off, shared]

    def integration_tools(
        configuration: PersonaToolConfiguration,
        tool_options: ToolOptions | None = None,
    ) -> set[str]:
        tools = _build(db_session, user, configuration, tool_options=tool_options)
        # The database can hold integrations of other tests.
        return {
            name
            for name in tools
            if any(name.startswith(_tool(integration, "")) for integration in own)
        }

    # The chat offers no tool of an integration that the user did not connect.
    assert integration_tools(default_agent) == set()
    # A connect card turns on only what the user can connect; one that the
    # user turned off is apart.
    assert {integration.id for integration in own} & set(
        card_chat_integrations(
            db_session, user.id, DEFAULT_PERSONA_ID, None, turned_off=False
        )
    ) == {unchosen.id, signed_in.id}
    assert {integration.id for integration in own} & set(
        card_chat_integrations(
            db_session, user.id, DEFAULT_PERSONA_ID, None, turned_off=True
        )
    ) == {turned_off.id}

    def turned_on(integration: Integration) -> bool:
        [state] = load_user_integration_states([user.id], db_session, [integration.id])
        return state.turned_on

    # A sign-in turns the integration on, also over a saved "off". The MCP
    # server of the test does not answer, so its key check is skipped.
    with patch("onyx.integrations.service.check_mcp_credential_fields"):
        save_connection_fields__no_commit(
            turned_off, user, {"api_key": "mine"}, db_session
        )
    db_session.flush()
    assert turned_on(turned_off)

    # A sign-in made before saved no choice: the chat of another agent asks
    # for none, and Connect on the card of the chat that asked turns it on.
    add_connection(
        db_session, unchosen, user.id, ConnectionSecret(fields={"api_key": "mine"})
    )
    chat_session_id = uuid4()
    turn_on_after_connect__no_commit(
        user, unchosen.id, AGENT_ID, chat_session_id, db_session
    )
    db_session.flush()
    assert not turned_on(unchosen)
    turn_on_after_connect__no_commit(
        user, unchosen.id, DEFAULT_PERSONA_ID, chat_session_id, db_session
    )
    db_session.flush()
    assert turned_on(unchosen)
    connected_tools = integration_tools(default_agent)
    assert any(name.startswith(_tool(unchosen, "")) for name in connected_tools)
    assert all(
        name.startswith((_tool(unchosen, ""), _tool(turned_off, "")))
        for name in connected_tools
    )


def test_an_mcp_server_with_no_loaded_actions_and_no_sign_in_gives_no_tool(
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

    assert _build(db_session, user, _configuration({server.id: {}})) == {}


def test_each_user_calls_with_their_own_key_and_everyone_with_the_org_key(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
) -> None:
    """A personal key goes only with the calls of its user; a user with no
    key gets no tool, never another user's key. The organization key goes
    with every user's calls."""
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
            tool = tools.get(_tool(integration, "listOrders"))
            sent[integration.name] = (
                tool.headers.get("X-Key") if isinstance(tool, RestTool) else None
            )
        return sent

    assert keys(alice) == {personal.name: "alice-key", shared.name: "org-key"}
    assert keys(bob) == {personal.name: "bob-key", shared.name: "org-key"}
    assert keys(carol) == {personal.name: None, shared.name: "org-key"}


def _oauth_openapi(
    db_session: Session,
    created: list[int],
    user: User,
    auth_mode: IntegrationAuthMode = IntegrationAuthMode.INDIVIDUAL,
) -> tuple[Integration, int]:
    """An API with an OAuth sign-in, of `user` or shared, whose access token
    expired, and the id of the connection."""
    api = _openapi(
        db_session,
        created,
        auth_mode=auth_mode,
        auth_method=IntegrationAuthMethod.OAUTH2,
    )
    oauth_client = new_oauth_client(
        IntegrationOAuthProviderMode.MANUAL, client_id="client", client_secret="secret"
    )
    oauth_client.integration_id = api.id
    db_session.add(oauth_client)
    _access(db_session, [api])
    connection = add_connection(
        db_session,
        api,
        user.id if auth_mode is IntegrationAuthMode.INDIVIDUAL else None,
        ConnectionSecret(access_token="old", refresh_token="refresh"),
        expires_at=expired(),
    )
    return api, connection.id


def _call(tool: Tool) -> tuple[ToolResult, list[dict[str, str]]]:
    """The result of one call, and the headers of each request it sent."""
    answer = MagicMock()
    answer.is_redirect = False
    answer.status_code = 200
    answer.headers = {"Content-Type": "application/json"}
    answer.raw.read1.side_effect = [b"{}", b""]
    with patch(
        "onyx.tools.tool_implementations.http_request.ssrf_safe_request",
        return_value=answer,
    ) as send:
        result = tool.run(
            ToolInvocation(
                call_id="orders",
                arguments={},
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            ToolContext(connector_auth_note=lambda _failure: "connector ids"),
        )
    assert isinstance(result, ToolResult)
    return result, [call.kwargs["headers"] for call in send.call_args_list]


def test_a_turn_does_not_wait_for_a_sign_in_server_and_a_call_renews_the_token(
    db_session: Session,
    user: User,
    integration_ids: list[int],
    token_endpoint: FakeTokenEndpoint,
) -> None:
    api, _ = _oauth_openapi(db_session, integration_ids, user)
    # The sign-in server does not answer while the turn builds its tools.
    token_endpoint.release = threading.Event()

    tools = _build(db_session, user, _configuration({api.id: {}}))

    assert set(tools) == {_tool(api, "listOrders"), _tool(api, "createOrder")}
    assert token_endpoint.requests == []

    token_endpoint.release.set()
    result, sent = _call(tools[_tool(api, "listOrders")])

    assert not result.is_error
    assert sent == [{"Authorization": "Bearer new-access"}]
    assert len(token_endpoint.requests) == 1


class _IdleGrants:
    """A service that rotates each refresh token, and ends one that nobody
    renews for ``limit``."""

    def __init__(self, limit: timedelta) -> None:
        self.limit = limit
        self.now = datetime.now(timezone.utc)
        self.renewed_at = self.now
        self.live = "refresh"
        self.requests = 0

    def send(self, request: httpx.Request, *, mcp: bool) -> httpx.Response:  # noqa: ARG002
        self.requests += 1
        sent = parse_qs(request.content.decode())["refresh_token"][0]
        if sent != self.live or self.now - self.renewed_at > self.limit:
            return httpx.Response(400, json={"error": "invalid_grant"})
        self.live, self.renewed_at = uuid4().hex, self.now
        return httpx.Response(
            200,
            json={
                "access_token": uuid4().hex,
                "refresh_token": self.live,
                "expires_in": 3600,
            },
        )


@pytest.mark.parametrize(
    "auth_mode", [IntegrationAuthMode.INDIVIDUAL, IntegrationAuthMode.SHARED]
)
def test_a_sign_in_that_no_call_uses_stays_alive_while_its_member_chats(
    db_session: Session,
    user: User,
    integration_ids: list[int],
    auth_mode: IntegrationAuthMode,
) -> None:
    api, connection_id = _oauth_openapi(db_session, integration_ids, user, auth_mode)
    grants = _IdleGrants(limit=timedelta(days=7))
    configuration = _configuration({api.id: {}})

    with patch("onyx.integrations.connections._send_token_request", grants.send):
        for _ in range(4):
            # Three days pass, and the member chats two times without the app.
            grants.now += timedelta(days=3)
            connection = get_connection_by_id(db_session, connection_id)
            assert connection is not None
            connection.expires_at = datetime.now(timezone.utc) - timedelta(days=3)
            db_session.commit()
            get_cache_backend().delete(f"{_ATTEMPT_KEY_PREFIX}{connection_id}")
            for _ in range(2):
                assert _build(db_session, user, configuration)
                assert renewal_work.wait_idle(timeout=30)
            db_session.expire_all()

    assert grants.requests == 4
    connection = get_connection_by_id(db_session, connection_id)
    assert connection is not None
    assert connection.status is IntegrationConnectionStatus.CONNECTED
    assert read_connection_secret(connection).refresh_token == grants.live


def test_idle_sign_ins_of_a_server_that_does_not_answer_take_few_threads(
    db_session: Session,
    user: User,
    integration_ids: list[int],
    token_endpoint: FakeTokenEndpoint,
) -> None:
    count = MAX_RENEWAL_THREADS + 2
    connections = []
    for _ in range(count):
        _, connection_id = _oauth_openapi(db_session, integration_ids, user)
        connection = get_connection_by_id(db_session, connection_id)
        assert connection is not None
        connections.append(connection)
    token_endpoint.release = threading.Event()

    try:
        for connection in connections:
            renew_idle_in_background([connection])
        running = [
            thread
            for thread in threading.enumerate()
            if thread.name == "integration-keep-alive"
        ]
    finally:
        token_endpoint.release.set()
        assert renewal_work.wait_idle(timeout=30)

    assert len(running) == MAX_RENEWAL_THREADS
    assert len(token_endpoint.requests) == MAX_RENEWAL_THREADS
    # The turn that found no free thread did not use up the attempt of the day.
    renew_idle_in_background(connections[MAX_RENEWAL_THREADS:])
    assert renewal_work.wait_idle(timeout=30)
    assert len(token_endpoint.requests) == count


def test_a_stop_of_the_server_saves_the_renewal_that_runs_and_starts_no_other(
    db_session: Session,
    user: User,
    integration_ids: list[int],
    token_endpoint: FakeTokenEndpoint,
) -> None:
    connections = []
    for _ in range(2):
        _, connection_id = _oauth_openapi(db_session, integration_ids, user)
        connection = get_connection_by_id(db_session, connection_id)
        assert connection is not None
        connections.append(connection)
    token_endpoint.release = threading.Event()
    renew_idle_in_background(connections)
    assert token_endpoint.entered.wait(timeout=30)

    stop = threading.Thread(target=finish_renewals)
    stop.start()
    while not _stopping.is_set():
        stop.join(timeout=0.01)
    token_endpoint.release.set()
    stop.join(timeout=30)

    assert not stop.is_alive()
    assert len(token_endpoint.requests) == 1
    db_session.expire_all()
    assert [read_connection_secret(c).refresh_token for c in connections] == [
        "new-refresh",
        "refresh",
    ]


def test_a_revoked_sign_in_fails_its_call_and_then_gives_no_tool(
    db_session: Session,
    user: User,
    integration_ids: list[int],
    token_endpoint: FakeTokenEndpoint,
) -> None:
    api, connection_id = _oauth_openapi(db_session, integration_ids, user)
    token_endpoint.status_code = 400
    token_endpoint.body = {"error": "invalid_grant"}
    configuration = _configuration({api.id: {}})
    tools = _build(db_session, user, configuration)

    result, sent = _call(tools[_tool(api, "listOrders")])

    assert result.is_error
    assert "refused to renew the sign-in" in result.text
    assert "connector ids" in result.text
    assert sent == []
    db_session.expire_all()
    connection = get_connection_by_id(db_session, connection_id)
    assert connection is not None
    assert connection.status is IntegrationConnectionStatus.NEEDS_RECONNECT
    assert _build(db_session, user, configuration) == {}


def test_a_sign_in_that_is_not_renewed_now_does_not_say_it_is_lost(
    db_session: Session,
    user: User,
    integration_ids: list[int],
    token_endpoint: FakeTokenEndpoint,
) -> None:
    api, _ = _oauth_openapi(db_session, integration_ids, user)
    token_endpoint.status_code = 503
    token_endpoint.body = {}
    configuration = _configuration({api.id: {}})
    tools = _build(db_session, user, configuration)

    result, sent = _call(tools[_tool(api, "listOrders")])

    assert result.is_error
    assert "Try again later" in result.text
    # No connect card: the sign-in can still be good.
    assert "connector ids" not in result.text
    assert isinstance(result.details, CustomToolCallSummary)
    assert result.details.error is not None
    assert not result.details.error.is_auth_error
    assert sent == []
    assert set(_build(db_session, user, configuration)) == set(tools)


@pytest.mark.parametrize("has_token", [True, False])
def test_only_a_client_credentials_app_without_a_token_asks_for_one_at_build(
    db_session: Session,
    user: User,
    integration_ids: list[int],
    token_endpoint: FakeTokenEndpoint,
    has_token: bool,
) -> None:
    server = _mcp(
        db_session,
        integration_ids,
        auth_mode=IntegrationAuthMode.SHARED,
        auth_method=IntegrationAuthMethod.CLIENT_CREDENTIALS,
        oauth_client=new_oauth_client(
            IntegrationOAuthProviderMode.MANUAL,
            client_id="client",
            client_secret="secret",
        ),
    )
    _access(db_session, [server])
    if has_token:
        add_connection(
            db_session,
            server,
            None,
            ConnectionSecret(access_token="old"),
            expires_at=expired(),
        )

    tools = _build(db_session, user, _configuration({server.id: {}}))

    assert _tool(server, "search") in tools
    assert len(token_endpoint.requests) == (0 if has_token else 1)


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
        _tool(rest, "listOrders")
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
    create = _tool(api, "createOrder")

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


def test_an_app_with_no_sign_in_gives_no_tool_in_an_interactive_chat(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    def app(mode: IntegrationAuthMode) -> Integration:
        return _openapi(
            db_session,
            integration_ids,
            auth_mode=mode,
            auth_method=IntegrationAuthMethod.API_KEY,
            header_template={"Authorization": "Bearer {api_key}"},
        )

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
    _access(db_session, [personal, shared, rejected])

    # The agent finds them with its connector functions and shows the user a
    # connect card, which does not pause the turn.
    assert (
        _build(
            db_session,
            user,
            _configuration({personal.id: {}, shared.id: {}, rejected.id: {}}),
        )
        == {}
    )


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

    assert tools[_tool(migrated, "createOrder")].approval is None
    assert tools[_tool(new, "createOrder")].approval == ToolApprovalScope(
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
        _tool(shared, "search"),
        _tool(shared, "update"),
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
    give_access(db_session, [mcp], for_everyone=False, owner_user_id=owner.id)
    db_session.add(Integration__User(integration_id=mcp.id, user_id=user.id))
    db_session.commit()
    configuration = _configuration({mcp.id: {}})

    def actions(member: User, on: PersonaToolConfiguration) -> set[str]:
        return {
            name
            for name in _build(db_session, member, on)
            if name.startswith(_tool(mcp, ""))
        }

    assert actions(user, configuration) == {
        _tool(mcp, "search"),
        _tool(mcp, "update"),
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
    give_access(db_session, [mcp], for_everyone=False, owner_user_id=owner.id)

    assert _build(db_session, get_anonymous_user(), _configuration({mcp.id: {}})) == {}


def test_the_default_agent_uses_the_integrations_that_are_on(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    on = _mcp(db_session, integration_ids)
    off = _openapi(db_session, integration_ids)
    available = _openapi(db_session, integration_ids)
    give_access(db_session, [on], turned_on_for=[user.id])
    _access(db_session, [off, available])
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

    ours = {name for name in tools if name.startswith(_tool(on, ""))}
    assert ours == {_tool(on, "search")}
    assert not any(name.startswith(_tool(off, "")) for name in tools)
    assert not any(name.startswith(_tool(available, "")) for name in tools)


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

    assert not any(name.startswith(_tool(mcp, "")) for name in tools)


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

    assert any(name.startswith(_tool(required, "")) for name in tools)
    assert any(name.startswith(_tool(other, "")) for name in tools)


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

    def build(expires_in: timedelta, refresh_token: str | None) -> dict[str, Tool]:
        account = MagicMock(
            access_token="login-token",
            refresh_token=refresh_token,
            expires_at=(datetime.now(timezone.utc) + expires_in).timestamp(),
        )
        with patch(
            "onyx.integrations.connections._live_login_account", return_value=account
        ):
            return _build(db_session, user, configuration)

    with patch(
        "onyx.integrations.connections._fresh_onyx_login_account"
    ) as renew_login:
        lost = build(timedelta(hours=-1), refresh_token=None)
        refused_token = uuid4().hex
        _back_off_refresh(refused_token)
        refused = build(timedelta(hours=-1), refresh_token=refused_token)
        renewable = build(timedelta(hours=-1), refresh_token=uuid4().hex)
        tools = build(timedelta(hours=1), refresh_token=None)

    assert lost == {}
    assert refused == {}
    # A call renews the login token, as it renews the token of an app.
    assert set(renewable) == set(tools)
    renew_login.assert_not_called()
    orders = tools[_tool(api, "listOrders")]
    assert isinstance(orders, RestTool)
    assert orders.headers == {"Authorization": "Bearer login-token"}


def test_a_mention_of_an_mcp_integration_records_its_server_names(
    db_session: Session, user: User, integration_ids: list[int]
) -> None:
    """The mention prompt names the tool prefix of each MCP server."""
    mcp = _mcp(db_session, integration_ids)
    give_access(db_session, [mcp], turned_on_for=[user.id])

    recorded = mentionable_integrations(
        user,
        DEFAULT_PERSONA_ID,
        [[IntegrationMention(integration_id=mcp.id)]],
        db_session,
        chat_session_id=None,
    )

    assert recorded[mcp.id].server_names == [mcp.name]


def _directory(
    db_session: Session,
    user: User,
    available: Collection[int] = (),
    suggested: Collection[int] = (),
) -> dict[str, DirectoryEntry]:
    return {
        entry.id: entry
        for entry in directory_entries(
            user,
            db_session,
            apps=ChatApps(loaded=frozenset(available)),
            suggested_unprompted=suggested,
        )
    }


def test_the_connector_directory_shows_each_role_what_it_can_act_on(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
) -> None:
    member = make_test_user("directory_member")
    admin = make_test_user("directory_admin", is_admin=True)
    connected = _openapi(
        db_session,
        integration_ids,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Key": "{api_key}"},
    )
    not_connected = _openapi(
        db_session,
        integration_ids,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Key": "{api_key}"},
    )
    # Only an admin can set up the organization account.
    shared = _openapi(
        db_session,
        integration_ids,
        auth_mode=IntegrationAuthMode.SHARED,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"X-Key": "{api_key}"},
    )
    _access(db_session, [not_connected, shared])
    # A sign-in turns the integration on for the user.
    give_access(db_session, [connected], turned_on_for=[member.id])
    add_connection(
        db_session, connected, member.id, ConnectionSecret(fields={"api_key": "k"})
    )
    db_session.commit()

    entries = _directory(db_session, member, available={connected.id, not_connected.id})
    mine = {
        f"integration:{integration.id}": integration
        for integration in (connected, not_connected, shared)
    }
    assert {
        entry_id: (entry.state, entry.enabled_in_chat, entry.may_suggest_unprompted)
        for entry_id, entry in entries.items()
        if entry_id in mine
    } == {
        f"integration:{connected.id}": (DirectoryState.CONNECTED, True, False),
        f"integration:{not_connected.id}": (
            DirectoryState.NOT_CONNECTED,
            False,
            True,
        ),
        f"integration:{shared.id}": (DirectoryState.NOT_AVAILABLE, False, False),
    }
    assert entries[f"integration:{connected.id}"].sample_tools == [
        "listOrders",
        "createOrder",
    ]
    # The directory holds only integrations: nobody, an admin included,
    # sees a catalog entry that nobody set up.
    assert all(entry_id.startswith("integration:") for entry_id in entries)
    admin_entries = _directory(db_session, admin)
    assert admin_entries
    assert all(entry_id.startswith("integration:") for entry_id in admin_entries)
    # An entry offered unprompted before is not offered unprompted again.
    again = _directory(
        db_session,
        member,
        available={not_connected.id},
        suggested={not_connected.id},
    )
    assert not again[f"integration:{not_connected.id}"].may_suggest_unprompted
    # Nor is one that this chat does not load once connected, and a
    # connected one that this chat does not load is not enabled in it.
    unloaded = _directory(db_session, member)
    assert (
        unloaded[f"integration:{not_connected.id}"].available_in_chat,
        unloaded[f"integration:{not_connected.id}"].may_suggest_unprompted,
        unloaded[f"integration:{connected.id}"].enabled_in_chat,
    ) == (False, False, False)
    # The Default Chat switch does not decide for a chat that loads the
    # integration anyway, such as a custom agent's or a task's: its working
    # sign-in makes it connected and enabled there, so it gets no card.
    turn_off_integrations(db_session, member.id, [connected])
    linked = _directory(db_session, member, available={connected.id})
    assert (
        linked[f"integration:{connected.id}"].state,
        linked[f"integration:{connected.id}"].enabled_in_chat,
    ) == (DirectoryState.CONNECTED, True)


def _card(
    db_session: Session,
    response: ChatMessage,
    integration: Integration,
    *,
    proactive: bool,
) -> None:
    create_question_request__no_commit(
        db_session,
        question_request_id=uuid4(),
        chat_session_id=response.chat_session_id,
        chat_message_id=response.id,
        tool_call_id="offer",
        questions=[
            ToolQuestion(
                id=CONNECT_QUESTION_ID,
                header="Connect",
                question=f"Connect {integration.name}?",
                options=[ToolQuestionOption(label="Connect", description="")],
                connect=ConnectTarget(
                    integration_id=integration.id,
                    name=integration.name,
                    proactive=proactive,
                ),
            ).model_dump(mode="json")
        ],
    )


def test_a_chat_offers_an_app_unprompted_once_and_only_one_it_loads(
    db_session: Session,
    make_test_user: MakeTestUser,
    integration_ids: list[int],
) -> None:
    """The chat's cards record its unprompted offers. The default agent loads
    an app that the user did not turn off, so its card can connect it. One
    that the user turned off it does not load; only a card on request can
    connect it."""
    member = make_test_user("directory_cards")
    offered, required, fresh, off = (
        _openapi(
            db_session,
            integration_ids,
            auth_mode=IntegrationAuthMode.INDIVIDUAL,
            auth_method=IntegrationAuthMethod.API_KEY,
            header_template={"X-Key": "{api_key}"},
        )
        for _ in range(4)
    )
    _access(db_session, [offered, required, fresh, off])
    turn_off_integrations(db_session, member.id, [off])
    chat = create_chat_session(db_session, None, member.id, DEFAULT_PERSONA_ID)
    response = ChatMessage(
        chat_session_id=chat.id,
        message="",
        token_count=0,
        message_type=MessageType.ASSISTANT,
    )
    db_session.add(response)
    db_session.flush()
    _card(db_session, response, offered, proactive=True)
    _card(db_session, response, required, proactive=False)
    db_session.commit()

    entries = {entry.id: entry for entry in ConnectorTurn(member, chat.id).entries()}

    assert {
        integration.id: (
            entries[f"integration:{integration.id}"].available_in_chat,
            entries[f"integration:{integration.id}"].may_suggest_unprompted,
        )
        for integration in (offered, required, fresh, off)
    } == {
        offered.id: (True, False),
        required.id: (True, True),
        fresh.id: (True, True),
        off.id: (True, False),
    }
    assert chat_apps(db_session, member, chat) == ChatApps(
        unchosen=frozenset({offered.id, required.id, fresh.id}),
        turned_off=frozenset({off.id}),
    )


def test_the_plugin_management_skill_comes_with_the_plugin_search(
    db_session: Session, user: User
) -> None:
    skills = list_chat_skills(db_session, user, with_sandbox=False)

    def names(tool_names: tuple[str, ...]) -> set[str]:
        return {skill.name for skill in skills_for_tools(skills, tool_names)}

    plugin_management = {
        name
        for name in names((SEARCH_PLUGINS_TOOL_NAME,))
        if "plugin-management" in name
    }
    assert plugin_management
    assert not plugin_management & names((SEARCH_MCP_REGISTRY_TOOL_NAME,))
    assert not plugin_management & names(())
