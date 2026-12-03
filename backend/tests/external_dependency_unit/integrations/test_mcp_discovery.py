"""MCP tool discovery against real servers: every page, failed pages, and
users whose credentials show different tools."""

from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastmcp import FastMCP
from mcp.server.lowlevel import Server
from mcp.types import (
    CallToolResult,
    ListToolsRequest,
    ListToolsResult,
    TextContent,
)
from mcp.types import Tool as MCPLibTool
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.db.enums import (
    IntegrationActionPolicyValue,
    IntegrationAuthMethod,
    IntegrationAuthMode,
)
from onyx.db.integration import list_integration_actions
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
from onyx.server.features.integrations.models import ConnectionFieldsRequest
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
    return MCPLibTool(name=name, description=f"The {name} tool.", inputSchema=_NO_INPUT)


def _lowlevel_server() -> Server:
    server: Server = Server("Per-user test server")

    def key() -> str:
        header = request_header(server, "authorization") or ""
        return header.removeprefix("Bearer ")

    @server.list_tools()
    async def list_tools(request: ListToolsRequest) -> ListToolsResult:
        names = KEY_TOOLS.get(key(), [])
        cursor = request.params.cursor if request.params else None
        page = int(cursor) if cursor else 0
        if page == 1 and _behavior.mode == "fail_second_page":
            raise RuntimeError("page two is down")
        start = page * 1
        tools = [_tool(name) for name in names[start : start + 1]]
        if _behavior.mode == "repeat_cursor":
            return ListToolsResult(tools=tools, nextCursor="1")
        if _behavior.mode == "empty_cursor" and cursor is None:
            # An opaque cursor can be the empty string.
            return ListToolsResult(tools=tools, nextCursor="")
        if _behavior.mode == "empty_cursor" and cursor == "":
            return ListToolsResult(tools=[_tool("after_empty_cursor")])
        if _behavior.mode == "endless":
            return ListToolsResult(tools=tools, nextCursor=str(page + 1))
        more = start + 1 < len(names)
        return ListToolsResult(tools=tools, nextCursor=str(page + 1) if more else None)

    @server.call_tool(validate_input=False)
    async def call_tool(name: str, _arguments: dict[str, Any]) -> CallToolResult:
        # The server's own authorization: a key calls only the tools it lists.
        if name not in KEY_TOOLS.get(key(), []):
            return CallToolResult(
                content=[TextContent(type="text", text=f"Unknown tool: {name}")],
                isError=True,
            )
        return CallToolResult(content=[TextContent(type="text", text=f"ran {name}")])

    return server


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


def test_a_refresh_saves_the_tools_of_every_page(
    db_session: Session, admin: User, created: list[int], paged_fastmcp_url: str
) -> None:
    integration, _ = make_mcp_integration(
        db_session, server_url=paged_fastmcp_url, tools=("tool_24",)
    )
    created.append(integration.id)
    give_access(db_session, [integration])
    set_policy(
        db_session, integration.id, "tool_24", IntegrationActionPolicyValue.BLOCKED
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


@pytest.mark.parametrize("mode", ["fail_second_page", "repeat_cursor", "endless"])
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

    with pytest.raises(OnyxError) as error:
        admin_api.refresh_integration_actions(integration.id, admin, db_session)

    assert error.value.status_code == 502
    db_session.rollback()
    assert _keys(integration.id, db_session) == ["old_one", "old_two"]


def _individual_integration(db_session: Session, admin: User, server_url: str) -> int:
    integration, _ = make_mcp_integration(
        db_session,
        server_url=server_url,
        tools=(),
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


def test_each_user_refresh_adds_that_users_tools(
    db_session: Session,
    admin: User,
    created: list[int],
    make_test_user: MakeTestUser,
    per_user_url: str,
) -> None:
    integration_id = _individual_integration(db_session, admin, per_user_url)
    created.append(integration_id)
    alice = make_test_user("discovery-alice")
    bob = make_test_user("discovery-bob")
    _connect(db_session, integration_id, alice, "alice-key")
    _connect(db_session, integration_id, bob, "bob-key")

    # Each user's chat starts a refresh with that user's own credential: the
    # timer of one user does not hold back the refresh of another.
    with patch.object(service, "start_thread_with_context") as start:
        for user in (alice, bob, alice):
            service.refresh_mcp_actions_in_background(
                integration_id, user.id, per_user=True
            )
    started = [call.kwargs["args"] for call in start.call_args_list]
    assert started == [(integration_id, alice.id), (integration_id, bob.id)]
    for args in started:
        service._refresh_mcp_actions(*args)

    # The saved actions are the union of both listings.
    assert _keys(integration_id, db_session) == ["alice_only", "bob_only", "shared"]

    # An admin refresh with the admin's credential is authoritative.
    admin_api.refresh_integration_actions(integration_id, admin, db_session)
    assert _keys(integration_id, db_session) == ["shared"]


def test_a_tool_that_the_users_server_does_not_list_fails_its_call(
    db_session: Session,
    admin: User,
    created: list[int],
    make_test_user: MakeTestUser,
    per_user_url: str,
) -> None:
    integration_id = _individual_integration(db_session, admin, per_user_url)
    created.append(integration_id)
    alice = make_test_user("discovery-alice-call")
    bob = make_test_user("discovery-bob-call")
    _connect(db_session, integration_id, alice, "alice-key")
    _connect(db_session, integration_id, bob, "bob-key")
    service._refresh_mcp_actions(integration_id, alice.id)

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


def test_the_refresh_timer_is_per_integration_for_a_shared_credential(
    make_test_user: MakeTestUser,
) -> None:
    alice = make_test_user("discovery-timer-alice")
    bob = make_test_user("discovery-timer-bob")
    integration_id = -abs(hash(uuid4())) % 1_000_000_000
    with patch.object(service, "start_thread_with_context") as start:
        for user in (alice, bob):
            service.refresh_mcp_actions_in_background(
                integration_id, user.id, per_user=False
            )
    assert start.call_count == 1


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
