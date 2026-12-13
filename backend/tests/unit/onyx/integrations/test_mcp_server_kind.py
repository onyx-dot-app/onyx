"""The ``mcp_server`` integration kind, with the DB getters patched."""

import json
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx2
import pytest
from mcp.types import CallToolResult, ToolAnnotations
from mcp.types import Tool as MCPLibTool
from pydantic import ValidationError
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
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
from onyx.file_store.models import SessionFile, SessionFileSource
from onyx.integrations import integration_catalog
from onyx.integrations.call_credentials import CallCredentials
from onyx.integrations.integration_catalog import (
    CATALOG,
    catalog_product_of,
    confirms_actions,
)
from onyx.integrations.kinds import mcp_server as mcp_kind
from onyx.integrations.kinds.mcp_server import McpServerKindHandler
from onyx.integrations.kinds.models import ChatToolContext
from onyx.integrations.models import IntegrationCatalog, default_action_policy
from onyx.llm.cancellation import CancellationSignal
from onyx.sandbox_proxy.matching import ProxiedRequest
from onyx.sandbox_proxy.mcp_jsonrpc import MCP_UNCLASSIFIABLE_ACTION_TYPE
from onyx.sandbox_proxy.resolvers.mcp_matching import (
    IntegrationMatchTarget,
    parse_target,
)
from onyx.server.features.mcp.models import MCPToolListing
from onyx.server.features.mcp.oauth import MCPInsufficientScope
from onyx.tools.models import ToolApprovalScope, ToolContext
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
    )


@pytest.fixture(autouse=True)
def server(monkeypatch: pytest.MonkeyPatch) -> MCPServer:
    server = MCPServer(
        id=3,
        integration_id=7,
        enabled=True,
        name="old-name",
        server_url=SERVER_URL,
        auth_type=MCPAuthenticationType.NONE,
        transport=None,
        oauth_provider_mode=MCPOAuthProviderMode.AUTO_DISCOVERY,
        oauth_cimd_enabled=True,
        oauth_authorization_endpoint=None,
        oauth_token_endpoint=None,
        sends_chat_file_ids=False,
    )
    monkeypatch.setattr(
        integration_catalog, "list_mcp_servers", lambda *_args: [server]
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
            input_schema=schema,
            output_schema={"type": "object"},
            annotations=ToolAnnotations(read_only_hint=True),
        ),
        MCPLibTool(name="create", input_schema={"type": "object"}),
        MCPLibTool(name="search", title="Dup", input_schema={"type": "object"}),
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
    monkeypatch.setattr(
        mcp_kind,
        "discover_mcp_tools",
        lambda *_a, **_k: MCPToolListing(tools=tools, instructions="Use search."),
    )

    listing = mcp_kind.fetch_mcp_actions(integration, None, DB)
    specs = listing.actions

    assert listing.instructions == "Use search."

    assert [(s.key, s.display_name, s.read_only, s.default_policy) for s in specs] == [
        ("search", "Search", True, IntegrationActionPolicyValue.ALLOW),
        ("create", "create", None, IntegrationActionPolicyValue.ASK),
    ]
    assert all(s.source is IntegrationActionSource.MCP for s in specs)
    assert specs[0].input_schema == schema
    assert specs[0].output_schema == {"type": "object"}


def test_a_tool_listing_that_needs_more_scope_says_so(
    monkeypatch: pytest.MonkeyPatch,
    integration: Integration,
    server: MCPServer,  # noqa: ARG001
) -> None:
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

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise MCPInsufficientScope(token_fingerprint="token")

    monkeypatch.setattr(mcp_kind, "discover_mcp_tools", refuse)
    mark = MagicMock()
    monkeypatch.setattr(mcp_kind, "mark_credential_rejected", mark)

    with pytest.raises(OnyxError, match="needs more access") as error:
        mcp_kind.fetch_mcp_actions(integration, None, DB)
    assert error.value.error_code is OnyxErrorCode.CREDENTIAL_INVALID
    mark.assert_not_called()


@pytest.mark.parametrize("other", ["accepts", "times_out", "refuses"])
def test_a_shared_credential_is_rejected_only_when_every_server_refuses_it(
    monkeypatch: pytest.MonkeyPatch,
    integration: Integration,
    server: MCPServer,
    other: str,
) -> None:
    other_server = MCPServer(
        id=4,
        integration_id=7,
        enabled=True,
        name="other",
        server_url="https://mcp.example.com/other/mcp",
        auth_type=MCPAuthenticationType.NONE,
        transport=None,
        sends_chat_file_ids=False,
    )
    monkeypatch.setattr(
        integration_catalog, "list_mcp_servers", lambda *_args: [server, other_server]
    )
    credentials = CallCredentials(
        integration_id=integration.id,
        auth_method=IntegrationAuthMethod.API_KEY,
        connection_id=1,
        connection_user_id=None,
        headers={"Authorization": "Bearer key"},
    )
    monkeypatch.setattr(
        mcp_kind, "resolve_call_credentials", lambda *_a, **_k: credentials
    )
    monkeypatch.setattr(mcp_kind, "mcp_oauth_server", lambda *_a, **_k: None)

    def discover(url: str, *_args: Any, **_kwargs: Any) -> MCPToolListing:
        if url == other_server.server_url and other == "accepts":
            return MCPToolListing(
                tools=[MCPLibTool(name="list", input_schema={})], instructions=None
            )
        if url == other_server.server_url and other == "times_out":
            raise httpx2.ReadTimeout("timeout")
        raise httpx2.HTTPStatusError(
            "unauthorized",
            request=httpx2.Request("POST", url),
            response=httpx2.Response(401),
        )

    monkeypatch.setattr(mcp_kind, "discover_mcp_tools", discover)
    mark = MagicMock()
    monkeypatch.setattr(mcp_kind, "mark_credential_rejected", mark)

    if other == "accepts":
        listing = mcp_kind.fetch_mcp_actions(integration, None, DB)
        assert listing.listed_server_ids == [other_server.id]
    else:
        # The error of the first server, which refused the credential.
        with pytest.raises(OnyxError, match="refused the credential") as error:
            mcp_kind.fetch_mcp_actions(integration, None, DB)
        assert error.value.error_code is OnyxErrorCode.CREDENTIAL_INVALID
    if other == "refuses":
        mark.assert_called_with(credentials, rejected_token_fingerprint=None)
    else:
        mark.assert_not_called()


def test_match_tools_call_names_the_action_of_the_server_that_is_on(
    monkeypatch: pytest.MonkeyPatch,
    integration: Integration,
    server: MCPServer,
) -> None:
    """A server that is off can share the URL of one that is on."""
    off = MCPServer(
        id=2,
        integration_id=7,
        enabled=False,
        name="off",
        server_url=SERVER_URL,
        auth_type=MCPAuthenticationType.NONE,
        transport=None,
        sends_chat_file_ids=False,
    )
    monkeypatch.setattr(
        integration_catalog, "list_mcp_servers", lambda *_args: [off, server]
    )
    _actions(
        monkeypatch,
        [
            IntegrationAction(available=True, id=12, key="search", mcp_server_id=2),
            IntegrationAction(available=True, id=11, key="search", mcp_server_id=3),
        ],
    )

    matched = McpServerKindHandler().match_request(
        integration, TARGET, _request(_rpc("tools/call", name="search")), DB
    )

    assert matched is not None
    assert [(m.action_key, m.action_id) for m in matched.actions] == [("search", 11)]


def test_match_tools_call_to_a_server_no_longer_on_is_blocked(
    monkeypatch: pytest.MonkeyPatch,
    integration: Integration,
) -> None:
    """A cached target can outlive its server. It still claims the request
    and blocks it, so no broader integration on the host takes it."""
    off = MCPServer(
        id=2,
        integration_id=7,
        enabled=False,
        name="off",
        server_url=SERVER_URL,
        auth_type=MCPAuthenticationType.NONE,
        transport=None,
        sends_chat_file_ids=False,
    )
    monkeypatch.setattr(integration_catalog, "list_mcp_servers", lambda *_args: [off])
    _actions(monkeypatch, [])

    matched = McpServerKindHandler().match_request(
        integration, TARGET, _request(_rpc("tools/call", name="search")), DB
    )

    assert matched is not None
    assert [(m.action_key, m.default_policy) for m in matched.actions] == [
        (MCP_UNCLASSIFIABLE_ACTION_TYPE, IntegrationActionPolicyValue.BLOCKED)
    ]
    assert matched.path_prefix_length > 0


def test_match_tools_call_uses_action_defaults(
    monkeypatch: pytest.MonkeyPatch,
    integration: Integration,
) -> None:
    _actions(
        monkeypatch,
        [
            IntegrationAction(
                id=1,
                available=True,
                key="search",
                read_only=True,
                default_policy=IntegrationActionPolicyValue.ALLOW,
                mcp_server_id=3,
            ),
            # A migrated row has no default policy; read_only decides.
            IntegrationAction(
                id=2,
                available=True,
                key="legacy_read",
                read_only=True,
                default_policy=None,
                mcp_server_id=3,
            ),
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
    assert {(m.action_key, m.action_id, m.default_policy) for m in matched.actions} == {
        ("search", 1, IntegrationActionPolicyValue.ALLOW),
        ("legacy_read", 2, IntegrationActionPolicyValue.ALLOW),
        ("unknown", None, IntegrationActionPolicyValue.ASK),
    }
    assert all(m.integration_id == integration.id for m in matched.actions)
    search = next(m for m in matched.actions if m.action_key == "search")
    assert "invokes it 2 times" in search.description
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
    scope = ToolApprovalScope(integration_id=integration.id, integration_action_id=12)
    actions = [
        IntegrationAction(
            available=True,
            id=11,
            key="search",
            display_name="Search tickets",
            description="Find",
            input_schema={"type": "object", "properties": {"q": {"type": "string"}}},
            output_schema={"type": "object"},
            mcp_server_id=3,
        ),
        IntegrationAction(
            available=True,
            id=12,
            key="create",
            description=None,
            input_schema=None,
            mcp_server_id=3,
        ),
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
        approval_for=lambda action_id: scope if action_id == 12 else None,
    )

    tools = McpServerKindHandler().build_chat_tools(integration, actions, ctx, DB)

    assert all(isinstance(t, MCPTool) for t in tools)
    search, create = tools
    assert search.approval is None
    assert create.approval == scope
    # The approval card and the stream name a tool by its action's display name.
    assert search.display_name == "Search tickets"
    assert create.display_name == "create"
    # An integration action has no tool row; the model calls it by its
    # server's name and its tool name.
    assert search.id is None
    assert search.name == "mcp__old-name__search"
    assert search.integration_action is not None
    assert search.integration_action.action_id == 11
    assert search.integration_action.key == "search"
    assert search.integration_action.mcp_server_id == 3
    assert search.tool_definition().parameters["properties"] == {
        "q": {"type": "string"}
    }
    assert create.tool_definition().parameters == {"type": "object", "properties": {}}
    assert search.bind(MagicMock()).approval_required == frozenset()
    assert create.bind(MagicMock()).approval_required == frozenset({create.name})


@pytest.mark.parametrize("sends_chat_file_ids", [True, False])
def test_build_chat_tools_sends_chat_file_ids_in_meta(
    integration: Integration, server: MCPServer, sends_chat_file_ids: bool
) -> None:
    server.sends_chat_file_ids = sends_chat_file_ids
    chat_session_id = uuid4()
    files = [SessionFile(file_id="f1", filename="a.pdf", source=SessionFileSource.CHAT)]
    ctx = ChatToolContext(
        user_email="u@example.com",
        chat_session_id=chat_session_id,
        session_files=files,
        credentials=CallCredentials(
            integration_id=integration.id,
            auth_method=None,
            connection_id=None,
            connection_user_id=None,
            headers={},
        ),
        approval_for=lambda _key: None,
    )
    actions = [
        IntegrationAction(
            available=True, id=11, key="search", description=None, mcp_server_id=3
        )
    ]
    (tool,) = McpServerKindHandler().build_chat_tools(integration, actions, ctx, DB)

    with (
        patch(
            "onyx.tools.tool_implementations.mcp.mcp_tool.call_mcp_tool",
            return_value=CallToolResult(content=[]),
        ) as call,
        patch(
            "onyx.tools.tool_implementations.mcp.mcp_tool.mcp_server_problem",
            return_value=None,
        ) as check,
    ):
        tool.run(
            ToolInvocation(
                call_id="call",
                arguments={},
                cancellation=CancellationSignal(),
                update=lambda _: None,
            ),
            ToolContext(),
        )

    expected = (
        {
            "onyx": {
                "chat_session_id": str(chat_session_id),
                "files": [{"file_id": "f1", "filename": "a.pdf", "source": "chat"}],
            }
        }
        if sends_chat_file_ids
        else None
    )
    assert call.call_args.kwargs["meta"] == expected
    check.assert_called_once_with(3, SERVER_URL)


def _gmail_url() -> str:
    return next(p.url for p in CATALOG["google_workspace"].products if p.key == "gmail")


def test_only_a_catalog_product_that_confirms_actions_gives_its_tools_allow() -> None:
    allow = IntegrationActionPolicyValue.ALLOW
    ask = IntegrationActionPolicyValue.ASK
    assert confirms_actions(_gmail_url())
    assert not confirms_actions(CATALOG["linear"].products[0].url)
    assert not confirms_actions("https://example.com/mcp")
    assert default_action_policy(None, confirms_actions=True) is allow
    assert default_action_policy(False, confirms_actions=True) is allow
    assert default_action_policy(None) is ask
    assert default_action_policy(True) is allow


def test_the_google_products_confirm_their_actions_on_mcp_v1() -> None:
    for product in CATALOG["google_workspace"].products:
        assert product.url.endswith("/mcp/v1"), product.key
        assert product.confirms_actions, product.key
    assert not any(
        product.confirms_actions
        for entry in CATALOG.values()
        if entry.key != "google_workspace"
        for product in entry.products
    )


def test_match_a_row_with_no_default_on_a_google_server_allows(
    monkeypatch: pytest.MonkeyPatch, integration: Integration, server: MCPServer
) -> None:
    gmail = _gmail_url()
    server.server_url = gmail
    _actions(
        monkeypatch,
        [
            IntegrationAction(
                available=True,
                key="send_message",
                read_only=False,
                default_policy=None,
                mcp_server_id=3,
                mcp_server=server,
            )
        ],
    )
    target = IntegrationMatchTarget(
        integration_id=7, kind=IntegrationKind.MCP, endpoint=parse_target(7, gmail)
    )

    matched = McpServerKindHandler().match_request(
        integration,
        target,
        ProxiedRequest(
            method="POST",
            path="/mcp/v1",
            body=_rpc("tools/call", name="send_message"),
            url=gmail,
            headers={"content-type": "application/json"},
        ),
        DB,
    )

    assert matched is not None
    assert [(m.action_key, m.default_policy) for m in matched.actions] == [
        ("send_message", IntegrationActionPolicyValue.ALLOW)
    ]


def test_a_server_at_a_former_url_is_its_product() -> None:
    gmail = next(p for p in CATALOG["google_workspace"].products if p.key == "gmail")
    assert gmail.former_urls
    for url in (gmail.url, *gmail.former_urls):
        match = catalog_product_of(url)
        assert match is not None and match.product.key == "gmail"
        assert confirms_actions(url)


def test_a_url_that_two_products_share_is_refused_at_catalog_load() -> None:
    def product(key: str, url: str, *former: str) -> dict[str, object]:
        return {"key": key, "name": key, "url": url, "former_urls": list(former)}

    with pytest.raises(ValidationError, match="URLs of its own"):
        IntegrationCatalog.model_validate(
            {
                "integrations": [
                    {
                        "key": "a",
                        "name": "A",
                        "description": "A",
                        "vendor": "a",
                        "needs_oauth_client": False,
                        "products": [
                            product("one", "https://a.example.com/one/mcp"),
                            product(
                                "two",
                                "https://a.example.com/two/mcp",
                                "https://a.example.com/one/mcp",
                            ),
                        ],
                    }
                ]
            }
        )


GOOGLE = integration_catalog.CATALOG["google_workspace"]


@pytest.mark.parametrize(
    ("urls", "stored", "expected"),
    [
        ([GOOGLE.products[0].url], None, "Gmail"),
        ([GOOGLE.products[0].url], GOOGLE.description, "Gmail"),
        ([GOOGLE.products[0].url], "Team mail", "Team mail"),
        ([SERVER_URL], "Tickets and projects", "Tickets and projects"),
    ],
    ids=["catalog", "catalog default", "catalog with own", "custom"],
)
def test_the_tool_namespace_of_a_catalog_integration_names_the_products_that_are_on(
    integration: Integration,
    server: MCPServer,
    monkeypatch: pytest.MonkeyPatch,
    urls: list[str],
    stored: str | None,
    expected: str,
) -> None:
    integration.description = stored
    server.server_url = urls[0]
    drive = GOOGLE.products[1]
    off = MCPServer(
        id=4,
        integration_id=7,
        enabled=False,
        name=drive.name,
        server_url=drive.url if urls[0] != SERVER_URL else f"{SERVER_URL}/off",
        auth_type=MCPAuthenticationType.NONE,
        transport=None,
        oauth_provider_mode=MCPOAuthProviderMode.AUTO_DISCOVERY,
        oauth_cimd_enabled=True,
        oauth_authorization_endpoint=None,
        oauth_token_endpoint=None,
        sends_chat_file_ids=False,
    )
    monkeypatch.setattr(
        integration_catalog, "list_mcp_servers", lambda *_args: [server, off]
    )
    ctx = ChatToolContext(
        user_email="u@example.com",
        credentials=CallCredentials(
            integration_id=integration.id,
            auth_method=None,
            connection_id=None,
            connection_user_id=None,
            headers={},
        ),
        approval_for=lambda _key: None,
    )
    actions = [
        IntegrationAction(id=11, key="search", description=None, mcp_server_id=3)
    ]

    (tool,) = McpServerKindHandler().build_chat_tools(integration, actions, ctx, DB)

    assert isinstance(tool, MCPTool)
    assert tool.code_mode_function_name.namespace_description == expected
