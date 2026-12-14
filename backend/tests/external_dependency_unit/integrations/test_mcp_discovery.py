"""MCP tool discovery against real servers: every page, failed pages, and
users whose credentials show different tools."""

import json
from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch

import anyio
import pytest
from fastmcp import FastMCP
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
)
from mcp.types import Tool as MCPLibTool
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.db.enums import (
    IntegrationActionPolicyValue,
    IntegrationAuthMethod,
    IntegrationAuthMode,
    MCPTransport,
)
from onyx.db.integration import list_integration_actions, list_mcp_servers
from onyx.db.models import User
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import service
from onyx.integrations.call_credentials import resolve_call_credentials
from onyx.integrations.kinds.mcp_server import McpServerKindHandler
from onyx.integrations.kinds.models import ChatToolContext
from onyx.integrations.models import CallCredentials, EffectivePolicy
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolResult
from onyx.server.features.integrations import admin_api, api
from onyx.server.features.integrations.models import (
    ConnectionFieldsRequest,
    IntegrationCreate,
    IntegrationUpdate,
    McpServerConfigInput,
)
from onyx.server.features.mcp.client import call_mcp_tool
from onyx.server.features.mcp.models import MCPCallResult
from onyx.server.security.models import SSRFProtectionLevel
from onyx.tools.models import ToolContext
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_mcp_integration,
    set_policy,
)
from tests.external_dependency_unit.mcp_test_servers import (
    lowlevel_http_app,
    request_header,
    serve_asgi,
)

TOOL_COUNT = 25
PAGE_SIZE = 4

_NO_INPUT: dict[str, Any] = {"type": "object", "properties": {}}


@pytest.fixture(scope="module")
def paged_fastmcp_url() -> Generator[str, None, None]:
    """A FastMCP server with TOOL_COUNT tools, PAGE_SIZE tools per page."""
    mcp = FastMCP("Paged test server", list_page_size=PAGE_SIZE)
    for index in range(TOOL_COUNT):

        def tool() -> str:
            return "ok"

        mcp.tool(tool, name=f"tool_{index:02d}", description=f"Tool {index}.")
    with serve_asgi(mcp.http_app(path="/mcp")) as base:
        yield f"{base}/mcp"


class ListingBehavior:
    """How the low-level server answers ``tools/list``, set by each test."""

    def __init__(self) -> None:
        # "ok", "fail_second_page", "repeat_cursor", "endless" or
        # "empty_cursor".
        self.mode = "ok"


_behavior = ListingBehavior()

# Each user's API key, and the tools that key shows.
KEY_TOOLS: dict[str, list[str]] = {
    "alice-key": ["shared", "alice_only"],
    "bob-key": ["shared", "bob_only"],
    "admin-key": ["shared"],
}


def _tool(name: str) -> MCPLibTool:
    return MCPLibTool(
        name=name, description=f"The {name} tool.", input_schema=_NO_INPUT
    )


def _lowlevel_server() -> Server:
    def key(ctx: ServerRequestContext[Any]) -> str:
        header = request_header(ctx, "authorization") or ""
        return header.removeprefix("Bearer ")

    async def list_tools(
        ctx: ServerRequestContext[Any], params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        names = KEY_TOOLS.get(key(ctx), [])
        cursor = params.cursor if params else None
        page = int(cursor) if cursor else 0
        if page == 1 and _behavior.mode == "fail_second_page":
            raise RuntimeError("page two is down")
        start = page * 1
        tools = [_tool(name) for name in names[start : start + 1]]
        if _behavior.mode == "repeat_cursor":
            return ListToolsResult(tools=tools, next_cursor="1")
        if _behavior.mode == "empty_cursor" and cursor is None:
            # An opaque cursor can be the empty string.
            return ListToolsResult(tools=tools, next_cursor="")
        if _behavior.mode == "empty_cursor" and cursor == "":
            return ListToolsResult(tools=[_tool("after_empty_cursor")])
        if _behavior.mode == "slow":
            await anyio.sleep(1)
        if _behavior.mode == "endless":
            return ListToolsResult(tools=tools, next_cursor=str(page + 1))
        more = start + 1 < len(names)
        return ListToolsResult(tools=tools, next_cursor=str(page + 1) if more else None)

    async def call_tool(
        ctx: ServerRequestContext[Any], params: CallToolRequestParams
    ) -> CallToolResult:
        # The server's own authorization: a key calls only the tools it lists.
        if params.name not in KEY_TOOLS.get(key(ctx), []):
            return CallToolResult(
                content=[TextContent(type="text", text=f"Unknown tool: {params.name}")],
                is_error=True,
            )
        return CallToolResult(
            content=[TextContent(type="text", text=f"ran {params.name}")]
        )

    return Server(
        "Per-user test server", on_list_tools=list_tools, on_call_tool=call_tool
    )


@pytest.fixture(scope="module")
def per_user_url() -> Generator[str, None, None]:
    with serve_asgi(lowlevel_http_app(_lowlevel_server())) as base:
        yield f"{base}/mcp"


@pytest.fixture(autouse=True)
def allow_loopback() -> Generator[None, None, None]:
    """The test servers listen on loopback, which only Disabled allows."""
    with patch(
        "onyx.server.features.mcp.ssrf.get_security_settings",
        return_value=MagicMock(ssrf_protection_level=SSRFProtectionLevel.DISABLED),
    ):
        yield


@pytest.fixture(autouse=True)
def behavior() -> Generator[ListingBehavior, None, None]:
    global _behavior
    _behavior = ListingBehavior()
    yield _behavior


@pytest.fixture
def admin(make_test_user: MakeTestUser) -> User:
    return make_test_user("discovery-admin", is_admin=True)


@pytest.fixture
def created(db_session: Session) -> Generator[list[int], None, None]:
    ids: list[int] = []
    yield ids
    delete_integrations(db_session, ids)


def _keys(integration_id: int, db_session: Session) -> list[str]:
    db_session.expire_all()
    return sorted(
        action.key for action in list_integration_actions(integration_id, db_session)
    )


def test_a_server_added_by_url_is_named_as_it_names_itself(
    db_session: Session, admin: User, created: list[int], paged_fastmcp_url: str
) -> None:
    integration = service.create_integration__no_commit(
        admin,
        IntegrationCreate(
            name="My tools",
            auth_mode=IntegrationAuthMode.NONE,
            config=McpServerConfigInput(server_url=paged_fastmcp_url),
        ),
        db_session,
    )
    db_session.commit()
    created.append(integration.id)

    (server,) = list_mcp_servers(integration.id, db_session)
    assert server.name == "Paged test server"
    # Its tools take its name; a rename of the integration keeps it.
    service.update_integration__no_commit(
        admin, integration.id, IntegrationUpdate(name="Renamed"), db_session
    )
    db_session.commit()
    db_session.refresh(server)
    assert server.name == "Paged test server"

    # A change of another server setting keeps the name too.
    service.update_integration__no_commit(
        admin,
        integration.id,
        IntegrationUpdate(
            config=McpServerConfigInput(
                server_url=paged_fastmcp_url, transport=MCPTransport.SSE
            )
        ),
        db_session,
    )
    db_session.commit()
    db_session.refresh(server)
    assert server.name == "Paged test server"


def test_a_refresh_saves_the_tools_of_every_page(
    db_session: Session, admin: User, created: list[int], paged_fastmcp_url: str
) -> None:
    integration, server = make_mcp_integration(
        db_session, server_url=paged_fastmcp_url, tools=("tool_24",)
    )
    created.append(integration.id)
    give_access(db_session, [integration])
    set_policy(
        db_session,
        integration.id,
        "tool_24",
        IntegrationActionPolicyValue.BLOCKED,
    )
    action_id = next(
        action.id
        for action in list_integration_actions(integration.id, db_session)
        if action.key == "tool_24"
    )

    refreshed = admin_api.refresh_integration_actions(integration.id, admin, db_session)

    assert sorted(action.key for action in refreshed.actions) == [
        f"tool_{index:02d}" for index in range(TOOL_COUNT)
    ]
    # The tool on the last page keeps its row and its policy.
    kept = next(
        action
        for action in list_integration_actions(integration.id, db_session)
        if action.key == "tool_24"
    )
    assert kept.id == action_id
    by_key = {action.key: action for action in refreshed.actions}
    assert by_key["tool_24"].admin_policy is EffectivePolicy.BLOCKED


@pytest.mark.parametrize(
    "mode", ["fail_second_page", "repeat_cursor", "endless", "slow"]
)
def test_an_incomplete_listing_leaves_the_saved_actions(
    db_session: Session,
    admin: User,
    created: list[int],
    per_user_url: str,
    behavior: ListingBehavior,
    mode: str,
) -> None:
    integration, _ = make_mcp_integration(
        db_session,
        server_url=per_user_url,
        tools=("old_one", "old_two"),
        header_template={"Authorization": "Bearer alice-key"},
    )
    created.append(integration.id)
    give_access(db_session, [integration])
    behavior.mode = mode

    with (
        # A slow list stops at the deadline for the whole list.
        patch("onyx.server.features.mcp.client.MAX_TOOL_LIST_SECONDS", 0.5),
        pytest.raises(OnyxError) as error,
    ):
        admin_api.refresh_integration_actions(integration.id, admin, db_session)

    assert error.value.status_code == 502
    db_session.rollback()
    assert _keys(integration.id, db_session) == ["old_one", "old_two"]


def _individual_integration(
    db_session: Session, admin: User, server_url: str, tools: tuple[str, ...] = ()
) -> int:
    integration, _ = make_mcp_integration(
        db_session,
        server_url=server_url,
        tools=tools,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"Authorization": "Bearer {api_key}"},
    )
    give_access(db_session, [integration])
    api.save_member_connection(
        integration.id,
        ConnectionFieldsRequest(fields={"api_key": "admin-key"}),
        admin,
        db_session,
    )
    return integration.id


def _connect(db_session: Session, integration_id: int, user: User, key: str) -> None:
    api.save_member_connection(
        integration_id,
        ConnectionFieldsRequest(fields={"api_key": key}),
        user,
        db_session,
    )


def test_a_members_refresh_adds_no_tools_on_a_per_user_server(
    db_session: Session,
    admin: User,
    created: list[int],
    make_test_user: MakeTestUser,
    per_user_url: str,
) -> None:
    integration_id = _individual_integration(db_session, admin, per_user_url)
    created.append(integration_id)
    admin_api.refresh_integration_actions(integration_id, admin, db_session)
    alice = make_test_user("discovery-alice")
    _connect(db_session, integration_id, alice, "alice-key")

    # Alice's credential lists a tool that other members cannot use; every
    # member sees the catalog, so the chat refresh does not add it.
    service._refresh_mcp_actions(integration_id, "alice-refresh")
    assert _keys(integration_id, db_session) == ["shared"]


def test_a_connection_test_keeps_the_tools_that_its_account_does_not_list(
    db_session: Session, admin: User, created: list[int], per_user_url: str
) -> None:
    integration_id = _individual_integration(
        db_session, admin, per_user_url, tools=("shared", "export")
    )
    created.append(integration_id)
    set_policy(
        db_session, integration_id, "export", IntegrationActionPolicyValue.BLOCKED
    )

    # The admin's key lists only "shared".
    result = admin_api.test_integration_connection(
        integration_id, None, admin, db_session
    )

    assert (result.outcome, result.action_count) == ("passed", 1)
    actions = admin_api.get_integration_actions(
        integration_id, admin, db_session
    ).actions
    by_key = {action.key: action for action in actions}
    assert sorted(by_key) == ["export", "shared"]
    assert by_key["export"].admin_policy is EffectivePolicy.BLOCKED


def test_a_tool_that_the_users_server_does_not_list_fails_its_call(
    db_session: Session,
    admin: User,
    created: list[int],
    make_test_user: MakeTestUser,
    per_user_url: str,
) -> None:
    # The catalog has a tool that Bob's account cannot use.
    integration_id = _individual_integration(
        db_session, admin, per_user_url, tools=("alice_only",)
    )
    created.append(integration_id)
    bob = make_test_user("discovery-bob-call")
    _connect(db_session, integration_id, bob, "bob-key")

    integration = service.get_integration_by_id(integration_id, db_session)
    assert integration is not None
    credentials = resolve_call_credentials(integration, bob, db_session)
    assert isinstance(credentials, CallCredentials)
    actions = [
        action
        for action in list_integration_actions(integration_id, db_session)
        if action.key == "alice_only"
    ]
    (tool,) = McpServerKindHandler().build_chat_tools(
        integration,
        actions,
        ChatToolContext(user_id=bob.id, credentials=credentials),
        db_session,
    )

    result = tool.run(
        ToolInvocation(
            call_id="alice-only",
            arguments={},
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
        ),
        ToolContext(),
    )

    assert isinstance(result, ToolResult)
    assert result.is_error
    assert "Unknown tool: alice_only" in result.content


def test_an_empty_string_cursor_reads_the_next_page(
    db_session: Session,
    admin: User,
    created: list[int],
    per_user_url: str,
    behavior: ListingBehavior,
) -> None:
    integration, _ = make_mcp_integration(
        db_session,
        server_url=per_user_url,
        tools=("after_empty_cursor",),
        header_template={"Authorization": "Bearer alice-key"},
    )
    created.append(integration.id)
    give_access(db_session, [integration])
    behavior.mode = "empty_cursor"

    admin_api.refresh_integration_actions(integration.id, admin, db_session)

    # The tool on the page after "" stays, with its policies.
    assert _keys(integration.id, db_session) == ["after_empty_cursor", "shared"]


@pytest.mark.parametrize("jsonrpc_body", [False, True])
def test_a_rate_limited_server_is_not_reported_as_unreachable(
    db_session: Session, admin: User, created: list[int], jsonrpc_body: bool
) -> None:
    async def too_many(scope: Any, receive: Any, send: Any) -> None:  # noqa: ARG001
        request = b""
        while True:
            message = await receive()
            request += message.get("body", b"")
            if not message.get("more_body"):
                break
        body = b""
        headers: list[tuple[bytes, bytes]] = []
        if jsonrpc_body and request:
            # A JSON-RPC error with the 429, as some servers send.
            body = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": json.loads(request).get("id"),
                    "error": {"code": -32000, "message": "Slow down"},
                }
            ).encode()
            headers = [(b"content-type", b"application/json")]
        await send({"type": "http.response.start", "status": 429, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    with serve_asgi(too_many) as base:
        integration, _ = make_mcp_integration(
            db_session, server_url=f"{base}/mcp", name="busy", tools=("old",)
        )
        created.append(integration.id)
        give_access(db_session, [integration])

        with pytest.raises(OnyxError) as error:
            admin_api.refresh_integration_actions(integration.id, admin, db_session)

    assert error.value.status_code == 429
    assert error.value.detail == "busy is limiting requests. Try again later."


def test_a_tool_result_over_one_mib_arrives() -> None:
    text = "x" * (2 * 1024 * 1024)

    async def call_tool(
        _ctx: ServerRequestContext[Any], _params: CallToolRequestParams
    ) -> CallToolResult:
        return CallToolResult(content=[TextContent(type="text", text=text)])

    # The stateless app answers a call as a server-sent event.
    server = Server("Large result server", on_call_tool=call_tool)
    with serve_asgi(lowlevel_http_app(server)) as base:
        result = call_mcp_tool(f"{base}/mcp", "large", {})
        assert isinstance(result, MCPCallResult)

    [content] = result.content
    assert isinstance(content, TextContent)
    assert content.text == text


def test_a_tool_result_over_one_mib_arrives_over_legacy_sse() -> None:
    text = "x" * (2 * 1024 * 1024)
    mcp = FastMCP("Large SSE result server")

    @mcp.tool
    def large() -> str:
        return text

    with serve_asgi(mcp.http_app(path="/sse", transport="sse")) as base:
        result = call_mcp_tool(f"{base}/sse", "large", {}, transport=MCPTransport.SSE)
        assert isinstance(result, MCPCallResult)

    [content] = result.content
    assert isinstance(content, TextContent)
    assert content.text == text


@pytest.mark.parametrize("transport", [MCPTransport.STREAMABLE_HTTP, MCPTransport.SSE])
def test_a_redirect_to_another_origin_names_the_new_url(
    db_session: Session, admin: User, created: list[int], transport: MCPTransport
) -> None:
    async def redirect(scope: Any, receive: Any, send: Any) -> None:  # noqa: ARG001
        while (await receive()).get("more_body"):
            pass
        await send(
            {
                "type": "http.response.start",
                "status": 307,
                "headers": [(b"location", b"https://mcp.example.test/mcp")],
            }
        )
        await send({"type": "http.response.body", "body": b""})

    with serve_asgi(redirect) as base:
        integration, server = make_mcp_integration(
            db_session, server_url=f"{base}/mcp", name="moved", tools=("old",)
        )
        server.transport = transport
        db_session.commit()
        created.append(integration.id)
        give_access(db_session, [integration])

        with pytest.raises(OnyxError) as error:
            admin_api.refresh_integration_actions(integration.id, admin, db_session)

    assert error.value.status_code == 400
    assert error.value.detail == (
        "moved redirects to https://mcp.example.test/mcp. "
        "If that is the correct server, use that URL as the server URL."
    )
