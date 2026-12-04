"""The ``mcp_server`` integration kind, with the DB getters patched."""

import json
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from mcp.types import Tool as MCPLibTool
from mcp.types import ToolAnnotations
from sqlalchemy.orm import Session

from onyx.db.enums import (
    IntegrationActionPolicyValue,
    IntegrationActionSource,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationKind,
    MCPAuthenticationType,
    MCPOAuthProviderMode,
)
from onyx.db.models import Integration, IntegrationAction, MCPServer
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.external_apps.matching.request import ProxiedRequest
from onyx.integrations.call_credentials import CallCredentials
from onyx.integrations.kinds import mcp_server as mcp_kind
from onyx.integrations.kinds.mcp_server import McpServerKindHandler
from onyx.integrations.kinds.models import ChatToolContext
from onyx.integrations.models import BUILTIN_ACTION_PREFIX
from onyx.sandbox_proxy.mcp_jsonrpc import MCP_UNCLASSIFIABLE_ACTION_TYPE
from onyx.sandbox_proxy.resolvers.mcp_matching import (
    IntegrationMatchTarget,
    parse_target,
)
from onyx.tools.models import ToolApprovalScope
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool

DB = MagicMock(spec=Session)
SERVER_URL = "https://mcp.example.com/linear/mcp"
TARGET = IntegrationMatchTarget(
    integration_id=7,
    kind=IntegrationKind.MCP,
    endpoint=parse_target(7, SERVER_URL),
)


@pytest.fixture
def integration() -> Integration:
    return Integration(
        id=7,
        kind=IntegrationKind.MCP,
        name="Linear",
        auth_mode=IntegrationAuthMode.NONE,
        mcp_server_id=3,
    )


@pytest.fixture(autouse=True)
def server(monkeypatch: pytest.MonkeyPatch) -> MCPServer:
    server = MCPServer(
        id=3,
        name="old-name",
        server_url=SERVER_URL,
        auth_type=MCPAuthenticationType.NONE,
        transport=None,
        oauth_provider_mode=MCPOAuthProviderMode.AUTO_DISCOVERY,
        oauth_cimd_enabled=True,
        oauth_authorization_endpoint=None,
        oauth_token_endpoint=None,
    )
    monkeypatch.setattr(
        mcp_kind, "get_mcp_server_for_integration", lambda *_args: server
    )
    return server


def _actions(monkeypatch: pytest.MonkeyPatch, rows: list[IntegrationAction]) -> None:
    monkeypatch.setattr(mcp_kind, "list_integration_actions", lambda *_args: rows)


def _rpc(method: str, **params: Any) -> bytes:
    return json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    ).encode()


def _request(
    body: bytes | None, url: str = SERVER_URL, method: str = "POST"
) -> ProxiedRequest:
    return ProxiedRequest(
        method=method,
        path="/linear/mcp",
        body=body,
        url=url,
        headers={"content-type": "application/json"},
    )


def test_discovered_tools_map_to_actions_with_read_only_defaults(
    monkeypatch: pytest.MonkeyPatch,
    integration: Integration,
    server: MCPServer,  # noqa: ARG001
) -> None:
    schema = {"type": "object", "properties": {"q": {"type": "string"}}}
    tools = [
        MCPLibTool(
            name="search",
            title="Search",
            description="Find",
            inputSchema=schema,
            outputSchema={"type": "object"},
            annotations=ToolAnnotations(readOnlyHint=True),
        ),
        MCPLibTool(name="create", inputSchema={"type": "object"}),
        MCPLibTool(name="search", title="Dup", inputSchema={"type": "object"}),
    ]
    credentials = CallCredentials(
        integration_id=integration.id,
        auth_method=None,
        connection_id=None,
        connection_user_id=None,
        headers={},
    )
    monkeypatch.setattr(
        mcp_kind, "resolve_call_credentials", lambda *_a, **_k: credentials
    )
    monkeypatch.setattr(mcp_kind, "mcp_oauth_server", lambda *_a, **_k: None)
    monkeypatch.setattr(mcp_kind, "discover_mcp_tools", lambda *_a, **_k: tools)

    specs = mcp_kind.fetch_mcp_actions(integration, None, DB)

    assert [(s.key, s.display_name, s.read_only, s.default_policy) for s in specs] == [
        ("search", "Search", True, IntegrationActionPolicyValue.ALLOW),
        ("create", "create", None, IntegrationActionPolicyValue.ASK),
    ]
    assert all(s.source is IntegrationActionSource.MCP for s in specs)
    assert specs[0].input_schema == schema
    assert specs[0].output_schema == {"type": "object"}


def test_mcp_tool_cannot_take_a_builtin_action_key(
    monkeypatch: pytest.MonkeyPatch,
    integration: Integration,
    server: MCPServer,  # noqa: ARG001
) -> None:
    tools = [
        MCPLibTool(
            name=f"{BUILTIN_ACTION_PREFIX}artifacts.delete",
            inputSchema={"type": "object"},
        )
    ]
    credentials = CallCredentials(
        integration_id=integration.id,
        auth_method=None,
        connection_id=None,
        connection_user_id=None,
        headers={},
    )
    monkeypatch.setattr(
        mcp_kind, "resolve_call_credentials", lambda *_a, **_k: credentials
    )
    monkeypatch.setattr(mcp_kind, "mcp_oauth_server", lambda *_a, **_k: None)
    monkeypatch.setattr(mcp_kind, "discover_mcp_tools", lambda *_a, **_k: tools)

    with pytest.raises(OnyxError, match="reserved") as error:
        mcp_kind.fetch_mcp_actions(integration, None, DB)
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT


def test_match_tools_call_uses_action_defaults(
    monkeypatch: pytest.MonkeyPatch,
    integration: Integration,
) -> None:
    _actions(
        monkeypatch,
        [
            IntegrationAction(
                key="search",
                read_only=True,
                default_policy=IntegrationActionPolicyValue.ALLOW,
            ),
            # A migrated row has no default policy; read_only decides.
            IntegrationAction(key="legacy_read", read_only=True, default_policy=None),
        ],
    )
    body = json.dumps(
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "search"},
            },
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "search"},
            },
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "legacy_read"},
            },
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "unknown"},
            },
        ]
    ).encode()

    matched = McpServerKindHandler().match_request(
        integration, TARGET, _request(body), DB
    )

    assert matched is not None
    assert {(m.action_key, m.default_policy) for m in matched.actions} == {
        ("search", IntegrationActionPolicyValue.ALLOW),
        ("legacy_read", IntegrationActionPolicyValue.ALLOW),
        ("unknown", IntegrationActionPolicyValue.ASK),
    }
    assert all(m.integration_id == integration.id for m in matched.actions)
    search = next(m for m in matched.actions if m.action_key == "search")
    assert "invokes it 2 times" in search.description
    # The integration name, not the old copy on the server row.
    assert "Linear" in search.description


@pytest.mark.parametrize(
    "body,method",
    [
        (_rpc("initialize"), "POST"),
        (_rpc("tools/list"), "POST"),
        (None, "GET"),
        (None, "DELETE"),
    ],
)
def test_match_protocol_message_is_empty_not_none(
    integration: Integration,
    body: bytes | None,
    method: str,
) -> None:
    matched = McpServerKindHandler().match_request(
        integration, TARGET, _request(body, method=method), DB
    )
    assert matched is not None
    assert matched.actions == []
    assert matched.path_prefix_length > 0


@pytest.mark.parametrize(
    "body",
    [b"not json", _rpc("tools/call"), _rpc("unknown/method"), b"[]"],
)
def test_match_unparsable_body_is_blocked(
    integration: Integration,
    body: bytes,
) -> None:
    matched = McpServerKindHandler().match_request(
        integration, TARGET, _request(body), DB
    )
    assert matched is not None
    assert [(m.action_key, m.default_policy) for m in matched.actions] == [
        (MCP_UNCLASSIFIABLE_ACTION_TYPE, IntegrationActionPolicyValue.BLOCKED)
    ]


def test_match_upgrade_request_is_blocked(
    integration: Integration,
) -> None:
    request = _request(None, method="GET").model_copy(
        update={"headers": {"Upgrade": "websocket", "Connection": "Upgrade"}}
    )
    matched = McpServerKindHandler().match_request(integration, TARGET, request, DB)
    assert matched is not None
    assert matched.actions[0].action_key == MCP_UNCLASSIFIABLE_ACTION_TYPE


@pytest.mark.parametrize(
    "url",
    [
        "https://other.example.com/linear/mcp",
        "https://mcp.example.com/github/mcp",
        "http://mcp.example.com/linear/mcp",
        "https://mcp.example.com:8443/linear/mcp",
        # Traversal out of the prefix does not count as the server.
        "https://mcp.example.com/linear/mcp/../../admin",
    ],
)
def test_match_request_for_another_target_is_none(
    integration: Integration,
    url: str,
) -> None:
    matched = McpServerKindHandler().match_request(
        integration, TARGET, _request(_rpc("tools/call", name="search"), url=url), DB
    )
    assert matched is None


def test_match_request_without_url_is_none(
    integration: Integration,
) -> None:
    request = ProxiedRequest(method="POST", path="/linear/mcp", body=_rpc("ping"))
    assert (
        McpServerKindHandler().match_request(integration, TARGET, request, DB) is None
    )


def test_build_chat_tools_sets_approval_and_schemas(
    integration: Integration,
    server: MCPServer,  # noqa: ARG001
) -> None:
    scope = ToolApprovalScope(integration_id=integration.id, action_id="create")
    actions = [
        IntegrationAction(
            id=11,
            key="search",
            description="Find",
            input_schema={"type": "object", "properties": {"q": {"type": "string"}}},
            output_schema={"type": "object"},
        ),
        IntegrationAction(id=12, key="create", description=None, input_schema=None),
    ]
    ctx = ChatToolContext(
        user_email="u@example.com",
        credentials=CallCredentials(
            integration_id=integration.id,
            auth_method=None,
            connection_id=None,
            connection_user_id=None,
            headers={},
        ),
        approval_for=lambda key: scope if key == "create" else None,
    )

    tools = McpServerKindHandler().build_chat_tools(integration, actions, ctx, DB)

    assert all(isinstance(t, MCPTool) for t in tools)
    search, create = tools
    assert search.approval is None
    assert create.approval == scope
    # An integration action has no tool row; its name has the integration id.
    assert search.id is None
    assert search.name.startswith(f"mcp__{integration.id}__")
    assert search.tool_definition().parameters["properties"] == {
        "q": {"type": "string"}
    }
    assert create.tool_definition().parameters == {"type": "object", "properties": {}}
    assert search.bind(MagicMock()).approval_required == frozenset()
    assert create.bind(MagicMock()).approval_required == frozenset({create.name})


def _chat_context(
    integration: Integration,
    *,
    headers: dict[str, str] | None = None,
    sign_in_host: str = SERVER_URL,
) -> ChatToolContext:
    user_id = (
        uuid4() if integration.auth_mode is IntegrationAuthMode.INDIVIDUAL else None
    )
    return ChatToolContext(
        user_id=user_id,
        credentials=CallCredentials(
            integration_id=integration.id,
            auth_method=integration.auth_method,
            connection_id=1,
            connection_user_id=user_id,
            headers=headers or {},
            sign_in_host=sign_in_host
            if integration.auth_method is IntegrationAuthMethod.OAUTH2
            else None,
        ),
    )


@pytest.mark.parametrize(
    "method", [IntegrationAuthMethod.API_KEY, IntegrationAuthMethod.OAUTH2]
)
def test_individual_chat_catalog_is_narrowed_per_credential(
    monkeypatch: pytest.MonkeyPatch,
    integration: Integration,
    method: IntegrationAuthMethod,
) -> None:
    integration.auth_mode = IntegrationAuthMode.INDIVIDUAL
    integration.auth_method = method
    actions = [
        IntegrationAction(key=name, input_schema={"type": "object"})
        for name in ["alice", "bob", "blocked"]
    ]
    offered = actions[:2]
    offered[0].input_schema = {
        "type": "object",
        "properties": {"saved": {"type": "string"}},
    }
    scope = ToolApprovalScope(integration_id=integration.id, action_id="alice")
    calls: list[dict[str, Any]] = []
    provider = MagicMock(
        side_effect=AssertionError("discovery must not reread OAuth storage")
    )
    monkeypatch.setattr(
        mcp_kind,
        "mcp_oauth_server",
        lambda *_a: MagicMock() if method is IntegrationAuthMethod.OAUTH2 else None,
    )
    monkeypatch.setattr(mcp_kind, "mcp_oauth_provider", provider)

    def discover(_url: str, headers: dict[str, str], **kwargs: Any) -> list[MCPLibTool]:
        calls.append(kwargs)
        assert headers["Authorization"] in ["alice", "bob"]
        assert "Host" not in headers
        assert headers["X-Trace"] == "trace"
        assert kwargs.get("auth") is None
        assert "auth_factory" not in kwargs
        return [
            MCPLibTool(name=headers["Authorization"], inputSchema={}),
            MCPLibTool(name="blocked", inputSchema={}),
            MCPLibTool(name="new_remote_tool", inputSchema={}),
        ]

    monkeypatch.setattr(mcp_kind, "discover_mcp_tools", discover)
    for name in ["alice", "bob"]:
        user_id = uuid4()
        ctx = ChatToolContext(
            user_id=user_id,
            credentials=CallCredentials(
                integration_id=integration.id,
                auth_method=method,
                connection_id=1,
                connection_user_id=user_id,
                headers={"Authorization": name},
                sign_in_host=SERVER_URL
                if method is IntegrationAuthMethod.OAUTH2
                else None,
            ),
            approval_for=lambda key: scope if key == "alice" else None,
            mcp_headers={
                "Host": "untrusted",
                "X-Trace": "trace",
                "Authorization": "override",
            },
        )
        tools = McpServerKindHandler().build_chat_tools(integration, offered, ctx, DB)
        assert [tool.code_mode_function_name.name for tool in tools] == [name]
        if name == "alice":
            assert tools[0].approval == scope
            assert tools[0].tool_definition().parameters == offered[0].input_schema
    provider.assert_not_called()
    assert len(calls) == 2
    assert all(call["all_pages"] and call["timeout_seconds"] == 5 for call in calls)


def test_shared_chat_catalog_does_not_discover(
    monkeypatch: pytest.MonkeyPatch, integration: Integration
) -> None:
    integration.auth_mode = IntegrationAuthMode.SHARED
    integration.auth_method = IntegrationAuthMethod.API_KEY
    discover = MagicMock(side_effect=AssertionError("shared catalog must stay stored"))
    monkeypatch.setattr(mcp_kind, "discover_mcp_tools", discover)
    monkeypatch.setattr(mcp_kind, "mcp_oauth_server", lambda *_a: None)
    ctx = _chat_context(integration)
    assert (
        len(
            McpServerKindHandler().build_chat_tools(
                integration, [IntegrationAction(key="saved")], ctx, DB
            )
        )
        == 1
    )
    discover.assert_not_called()


@pytest.mark.parametrize("status", [401, 403, 500, None])
def test_individual_discovery_failure_never_falls_back_to_saved_catalog(
    monkeypatch: pytest.MonkeyPatch, integration: Integration, status: int | None
) -> None:
    from httpx import HTTPStatusError, Request, Response

    from onyx.llm.cancellation import AgentCancelled

    integration.auth_mode = IntegrationAuthMode.INDIVIDUAL
    integration.auth_method = IntegrationAuthMethod.API_KEY
    request = Request("POST", SERVER_URL)
    error = (
        AgentCancelled()
        if status is None
        else HTTPStatusError(
            "upstream", request=request, response=Response(status, request=request)
        )
    )
    monkeypatch.setattr(mcp_kind, "discover_mcp_tools", MagicMock(side_effect=error))
    monkeypatch.setattr(mcp_kind, "mcp_oauth_server", lambda *_a: None)
    rejected = MagicMock()
    monkeypatch.setattr(mcp_kind, "mark_credential_rejected", rejected)
    ctx = _chat_context(integration)
    if status is None:
        with pytest.raises(AgentCancelled):
            McpServerKindHandler().build_chat_tools(
                integration, [IntegrationAction(key="saved")], ctx, DB
            )
    else:
        assert (
            McpServerKindHandler().build_chat_tools(
                integration, [IntegrationAction(key="saved")], ctx, DB
            )
            == []
        )
    assert rejected.call_count == (1 if status == 401 else 0)
    if status == 401:
        assert rejected.call_args.args[0] is ctx.credentials


def test_oauth_discovery_rejects_a_credential_for_another_destination(
    monkeypatch: pytest.MonkeyPatch, integration: Integration
) -> None:
    integration.auth_mode = IntegrationAuthMode.INDIVIDUAL
    integration.auth_method = IntegrationAuthMethod.OAUTH2
    ctx = _chat_context(integration, sign_in_host="https://old.example.com/mcp")
    discover = MagicMock(side_effect=AssertionError("must not send the old credential"))
    monkeypatch.setattr(mcp_kind, "discover_mcp_tools", discover)
    monkeypatch.setattr(mcp_kind, "mcp_oauth_server", lambda *_a: None)
    assert (
        McpServerKindHandler().build_chat_tools(
            integration, [IntegrationAction(key="saved")], ctx, DB
        )
        == []
    )
    discover.assert_not_called()


@pytest.mark.parametrize("blocked_stage", ["checkout", "query"])
def test_oauth_catalog_does_not_enter_blocked_sdk_storage(
    monkeypatch: pytest.MonkeyPatch, integration: Integration, blocked_stage: str
) -> None:
    import threading
    from collections.abc import Iterator
    from concurrent.futures import Future
    from contextlib import contextmanager
    from unittest.mock import AsyncMock

    import httpx
    from mcp.client.auth import OAuthClientProvider
    from mcp.shared.auth import OAuthClientMetadata
    from pydantic import AnyUrl

    from onyx.server.features.mcp import client as mcp_client
    from onyx.server.features.mcp import oauth as mcp_oauth

    integration.auth_mode = IntegrationAuthMode.INDIVIDUAL
    integration.auth_method = IntegrationAuthMethod.OAUTH2
    entered = threading.Event()
    release = threading.Event()
    outcome: Future[list[MCPTool]] = Future()

    def block() -> None:
        entered.set()
        assert release.wait(2), "test must release the blocked database operation"

    @contextmanager
    def session() -> Iterator[MagicMock]:
        if blocked_stage == "checkout":
            block()
        yield DB

    def read(*_args: Any) -> None:
        if blocked_stage == "query":
            block()

    monkeypatch.setattr(mcp_oauth, "get_session_with_current_tenant", session)
    monkeypatch.setattr(mcp_oauth, "get_connection", read)
    storage = mcp_oauth.IntegrationTokenStorage(integration.id, uuid4())
    monkeypatch.setattr(storage, "get_client_info", AsyncMock(return_value=None))
    provider = OAuthClientProvider(
        server_url=SERVER_URL,
        client_metadata=OAuthClientMetadata(
            redirect_uris=[AnyUrl("https://onyx.example.test/callback")]
        ),
        storage=storage,
        redirect_handler=AsyncMock(),
        callback_handler=AsyncMock(),
    )
    make_provider = MagicMock(return_value=provider)
    monkeypatch.setattr(mcp_kind, "mcp_oauth_provider", make_provider)
    monkeypatch.setattr(mcp_kind, "mcp_oauth_server", lambda *_a: MagicMock())
    monkeypatch.setattr(mcp_kind, "_CHAT_DISCOVERY_TIMEOUT_SECONDS", 0.05)

    async def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        if "id" not in payload:
            return httpx.Response(202)
        assert request.headers["Authorization"] == "Bearer resolved-token"
        result = (
            {
                "protocolVersion": payload["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "test", "version": "1"},
            }
            if payload["method"] == "initialize"
            else {"tools": [{"name": "saved", "inputSchema": {"type": "object"}}]}
        )
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": payload["id"], "result": result}
        )

    def http_client(**kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(mcp_client, "mcp_ssrf_httpx_client_factory", http_client)
    ctx = _chat_context(integration, headers={"Authorization": "Bearer resolved-token"})

    def build() -> None:
        try:
            outcome.set_result(
                McpServerKindHandler().build_chat_tools(
                    integration, [IntegrationAction(key="saved")], ctx, DB
                )
            )
        except BaseException as error:
            outcome.set_exception(error)

    worker = threading.Thread(target=build, daemon=True)
    worker.start()
    try:
        assert len(outcome.result(timeout=0.5)) == 1
        assert not entered.is_set()
        make_provider.assert_not_called()
    finally:
        release.set()
        worker.join(2)
        assert not worker.is_alive()
