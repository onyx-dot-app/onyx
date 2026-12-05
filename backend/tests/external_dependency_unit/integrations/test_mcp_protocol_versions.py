"""The MCP client against real servers of both protocol eras.

A FastMCP 4 server speaks 2026-07-28 and answers `server/discover`. A FastMCP
3.4.10 server (mcp 1.30) knows only the `initialize` handshake of 2025-11-25,
so the client must fall back to it.

The interactive tests call the mock tools of
`mock_services/mcp_test_server/elicitation_tools.py`: 2026-07-28 elicitation
in a tools/call result, its continuation, progress and cancellation.
"""

import asyncio
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Annotated, Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx2
import pytest
import uvicorn
from fastmcp import FastMCP
from mcp import ClientSession
from mcp.types import CallToolResult, ElicitResult, TextContent
from pydantic import Field
from sqlalchemy.orm import Session

from onyx.cache.factory import get_cache_backend
from onyx.db.enums import IntegrationAuthMode, MCPTransport
from onyx.db.integration import list_integration_actions
from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import service
from onyx.llm.cancellation import AgentCancelled, CancellationSignal
from onyx.server.features.integrations import admin_api
from onyx.server.features.integrations.models import (
    AdminIntegrationDetail,
    IntegrationCreate,
    IntegrationUpdate,
    McpServerConfigInput,
)
from onyx.server.features.mcp.client import (
    call_mcp_client_function_async,
    call_mcp_tool,
    discover_mcp_tools,
)
from onyx.server.features.mcp.models import (
    MCPCallProgress,
    MCPCallResult,
    MCPInputRequired,
)
from onyx.server.security.models import SSRFProtectionLevel
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.integration.mock_services.mcp_test_server.elicitation_tools import (
    BILLING_KEY,
    BILLING_URL,
    BOOKING_KEY,
    BOOKING_SCHEMA,
    add_elicitation_tools,
)

MODERN_VERSION = "2026-07-28"
LEGACY_VERSION = "2025-11-25"
# Two hours: longer than the hourly refresh, so the hint delays it.
PUBLIC_TTL_SECONDS = 2 * 60 * 60
LEGACY_SERVER_SCRIPT = Path(__file__).with_name("legacy_mcp_server.py")


@pytest.fixture(autouse=True)
def _allow_loopback() -> Generator[None, None, None]:
    # The test servers listen on loopback, which only Disabled allows.
    with patch(
        "onyx.server.features.mcp.ssrf.get_security_settings",
        return_value=MagicMock(ssrf_protection_level=SSRFProtectionLevel.DISABLED),
    ):
        yield


def _serve_in_process(mcp: FastMCP) -> Generator[str, None, None]:
    # The server takes the bound socket, so no other process can take the port.
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            mcp.http_app(path="/mcp"), host="127.0.0.1", port=port, log_level="error"
        )
    )
    thread = threading.Thread(
        target=lambda: asyncio.run(server.serve(sockets=[sock])), daemon=True
    )
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("MCP test server did not start")
            time.sleep(0.05)  # test-flakes: allow uvicorn exposes no startup event
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()


def _modern_server(cache_scope: str) -> FastMCP:
    mcp = FastMCP(
        "Modern server",
        cache_ttl=PUBLIC_TTL_SECONDS,
        cache_scope="public" if cache_scope == "public" else "private",
        # One tool on each page, so discovery must follow the cursor.
        list_page_size=1,
    )

    @mcp.tool
    def hello(name: str) -> str:
        """Say hi."""
        return f"Hello, {name}!"

    @mcp.tool
    def weather(
        region: Annotated[str, Field(json_schema_extra={"x-mcp-header": "Region"})],
    ) -> str:
        """Report the weather. A 2026-07-28 client mirrors `region` in a header."""
        return f"Sunny in {region}"

    return mcp


@pytest.fixture(scope="module")
def modern_server_url() -> Generator[str, None, None]:
    yield from _serve_in_process(_modern_server("public"))


@pytest.fixture(scope="module")
def private_hint_server_url() -> Generator[str, None, None]:
    yield from _serve_in_process(_modern_server("private"))


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module", params=["http", "sse"])
def legacy_server(
    request: pytest.FixtureRequest,
) -> Generator[tuple[str, MCPTransport], None, None]:
    """FastMCP 3.4.10 in its own environment, over Streamable HTTP or SSE."""
    uv = shutil.which("uv")
    if uv is None:
        raise RuntimeError("The legacy MCP server needs uv on PATH")
    transport: str = request.param
    port = _free_port()
    process = subprocess.Popen(
        [
            uv,
            "run",
            "--no-project",
            "--isolated",
            "--python",
            "3.13",
            "--with",
            "fastmcp==3.4.10",
            "python",
            str(LEGACY_SERVER_SCRIPT),
            str(port),
            transport,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        # The first run installs FastMCP 3 into the uv cache.
        deadline = time.monotonic() + 180
        while True:
            if process.poll() is not None:
                raise RuntimeError("The legacy MCP server exited during startup")
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            if time.monotonic() > deadline:
                raise TimeoutError("The legacy MCP server did not start")
            time.sleep(0.2)  # test-flakes: allow polls a child port
        if transport == "sse":
            yield f"http://127.0.0.1:{port}/sse", MCPTransport.SSE
        else:
            yield f"http://127.0.0.1:{port}/mcp", MCPTransport.STREAMABLE_HTTP
    finally:
        process.terminate()
        process.wait(timeout=10)


def _text(result: CallToolResult | MCPInputRequired) -> str:
    assert isinstance(result, CallToolResult), result
    return "".join(
        block.text for block in result.content if isinstance(block, TextContent)
    )


def _completed(result: MCPCallResult | MCPInputRequired) -> MCPCallResult:
    assert isinstance(result, MCPCallResult), result
    return result


def _waiting(result: MCPCallResult | MCPInputRequired) -> MCPInputRequired:
    assert isinstance(result, MCPInputRequired), result
    return result


async def _protocol_version(session: ClientSession) -> str | None:
    return session.protocol_version


def _negotiated_version(server_url: str, transport: MCPTransport) -> str | None:
    return asyncio.run(
        call_mcp_client_function_async(
            _protocol_version, server_url, transport=transport
        )
    )


def test_a_current_server_speaks_2026_07_28(modern_server_url: str) -> None:
    assert (
        _negotiated_version(modern_server_url, MCPTransport.STREAMABLE_HTTP)
        == MODERN_VERSION
    )

    listing = discover_mcp_tools(modern_server_url)
    assert sorted(tool.name for tool in listing.tools) == ["hello", "weather"]
    assert listing.refresh_ttl_seconds == PUBLIC_TTL_SECONDS

    result = _completed(call_mcp_tool(modern_server_url, "hello", {"name": "Ada"}))
    assert not result.is_error
    assert _text(result) == "Hello, Ada!"


def test_a_call_sends_the_headers_that_the_tool_declares(
    modern_server_url: str,
) -> None:
    # Each call opens a new session that has not listed the tool, so the
    # client learns the x-mcp-header of `region` only when the server asks.
    result = _completed(call_mcp_tool(modern_server_url, "weather", {"region": "Oslo"}))
    assert not result.is_error
    assert _text(result) == "Sunny in Oslo"


def test_an_older_server_gets_the_initialize_handshake(
    legacy_server: tuple[str, MCPTransport],
) -> None:
    server_url, transport = legacy_server
    assert _negotiated_version(server_url, transport) == LEGACY_VERSION

    listing = discover_mcp_tools(server_url, transport=transport)
    assert sorted(tool.name for tool in listing.tools) == [
        "elicitation_offered",
        "hello",
    ]
    assert listing.refresh_ttl_seconds is None

    result = _completed(
        call_mcp_tool(server_url, "hello", {"name": "Ada"}, transport=transport)
    )
    assert not result.is_error
    assert _text(result) == "Hello, Ada!"

    # The handshake does not offer elicitation, which only a 2026-07-28 call
    # can wait for.
    offered = call_mcp_tool(
        server_url,
        "elicitation_offered",
        {},
        transport=transport,
        offer_elicitation=True,
    )
    assert _text(offered) == "not offered"


def test_a_private_cache_hint_does_not_delay_the_refresh(
    private_hint_server_url: str,
) -> None:
    listing = discover_mcp_tools(private_hint_server_url)
    assert listing.refresh_ttl_seconds is None


def test_stdio_is_refused_before_any_connection() -> None:
    with pytest.raises(OnyxError) as error:
        discover_mcp_tools("http://127.0.0.1:1/mcp", transport=MCPTransport.STDIO)
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert "STDIO is not supported" in error.value.detail


# A STDIO config usually holds a command, not a URL.
@pytest.mark.parametrize(
    "server_url", ["https://mcp.example.com/mcp", "npx -y @example/mcp-server"]
)
def test_stdio_integration_is_refused(
    db_session: Session, make_test_user: MakeTestUser, server_url: str
) -> None:
    admin: User = make_test_user("mcp-stdio-admin", is_admin=True)
    with pytest.raises(OnyxError) as error:
        admin_api.create_integration(
            IntegrationCreate(
                name=f"mcp-{uuid4().hex[:8]}",
                auth_mode=IntegrationAuthMode.NONE,
                config=McpServerConfigInput(
                    server_url=server_url,
                    transport=MCPTransport.STDIO,
                ),
            ),
            admin,
            db_session,
        )
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert "STDIO is not supported" in error.value.detail


def _create_integration(
    db_session: Session, admin: User, server_url: str
) -> AdminIntegrationDetail:
    detail = admin_api.create_integration(
        IntegrationCreate(
            name=f"mcp-{uuid4().hex[:8]}",
            auth_mode=IntegrationAuthMode.NONE,
            config=McpServerConfigInput(server_url=server_url),
        ),
        admin,
        db_session,
    )
    db_session.commit()
    return detail


def _refresh_inline(before: Callable[[], None] = lambda: None) -> Any:
    """Run the chat background refresh in this thread; ``before`` runs first."""

    def run(target: Callable[..., None], *, args: tuple[Any, ...], **_: Any) -> None:
        before()
        target(*args)

    return patch.object(service, "start_thread_with_context", run)


def test_a_public_cache_hint_delays_the_background_refresh(
    db_session: Session,
    make_test_user: MakeTestUser,
    modern_server_url: str,
    request: pytest.FixtureRequest,
) -> None:
    admin: User = make_test_user("mcp-ttl-admin", is_admin=True)
    detail = _create_integration(db_session, admin, modern_server_url)
    assert sorted(
        action.key for action in list_integration_actions(detail.id, db_session)
    ) == ["hello", "weather"]

    with _refresh_inline():
        service.refresh_mcp_actions_in_background(detail.id)

    key = f"{service._MCP_ACTIONS_REFRESH_KEY_PREFIX}{detail.id}"
    request.addfinalizer(lambda: get_cache_backend().delete(key))
    assert (
        service.MCP_ACTIONS_REFRESH_INTERVAL_S
        < get_cache_backend().ttl(key)
        <= PUBLIC_TTL_SECONDS
    )

    # A new server URL ends the hold of the old server's hint.
    admin_api.update_integration(
        detail.id,
        IntegrationUpdate(
            config=McpServerConfigInput(server_url=modern_server_url + "/")
        ),
        admin,
        db_session,
    )
    assert get_cache_backend().get(key) is None


def test_a_refresh_does_not_restore_a_hold_that_an_update_ended(
    db_session: Session, make_test_user: MakeTestUser, modern_server_url: str
) -> None:
    admin: User = make_test_user("mcp-ttl-race-admin", is_admin=True)
    detail = _create_integration(db_session, admin, modern_server_url)
    key = f"{service._MCP_ACTIONS_REFRESH_KEY_PREFIX}{detail.id}"

    # An update deletes the key while the refresh still loads the tools.
    with _refresh_inline(before=lambda: get_cache_backend().delete(key)):
        service.refresh_mcp_actions_in_background(detail.id)

    assert get_cache_backend().get(key) is None


@pytest.fixture(scope="module")
def interactive_server_url() -> Generator[str, None, None]:
    mcp = FastMCP("Interactive server")
    add_elicitation_tools(mcp)
    yield from _serve_in_process(mcp)


def test_a_call_asks_for_input_only_when_offered(
    interactive_server_url: str,
) -> None:
    plain = _completed(
        call_mcp_tool(interactive_server_url, "book_table", {"restaurant": "Nopa"})
    )
    assert "cannot answer forms" in _text(plain)

    waiting = _waiting(
        call_mcp_tool(
            interactive_server_url,
            "book_table",
            {"restaurant": "Nopa"},
            offer_elicitation=True,
        )
    )
    request = waiting.elicitations[BOOKING_KEY]
    assert request.mode == "form"
    assert request.message == "How many people, and when, at Nopa?"
    assert request.requested_schema == BOOKING_SCHEMA
    assert waiting.request_state is not None


@pytest.mark.parametrize(
    "answer,expected",
    [
        (
            ElicitResult(
                action="accept", content={"party_size": 2, "date": "2026-12-24"}
            ),
            "Booked Nopa for 2 on 2026-12-24 (any seating).",
        ),
        (ElicitResult(action="decline"), "The user chose decline; nothing was booked."),
        (ElicitResult(action="cancel"), "The user chose cancel; nothing was booked."),
    ],
)
def test_the_answer_continues_the_same_call(
    interactive_server_url: str, answer: ElicitResult, expected: str
) -> None:
    waiting = _waiting(
        call_mcp_tool(
            interactive_server_url,
            "book_table",
            {"restaurant": "Nopa"},
            offer_elicitation=True,
        )
    )
    # A new connection continues the call: the request state carries it.
    result = _completed(
        call_mcp_tool(
            interactive_server_url,
            "book_table",
            {"restaurant": "Nopa"},
            offer_elicitation=True,
            input_responses={BOOKING_KEY: answer},
            request_state=waiting.request_state,
        )
    )
    assert _text(result) == expected


def test_a_url_request_names_its_link(interactive_server_url: str) -> None:
    waiting = _waiting(
        call_mcp_tool(
            interactive_server_url, "confirm_billing", {}, offer_elicitation=True
        )
    )
    request = waiting.elicitations[BILLING_KEY]
    assert (request.mode, request.url) == ("url", BILLING_URL)
    result = call_mcp_tool(
        interactive_server_url,
        "confirm_billing",
        {},
        offer_elicitation=True,
        input_responses={BILLING_KEY: ElicitResult(action="accept")},
        request_state=waiting.request_state,
    )
    assert _text(result) == "Billing link answer: accept."


def test_a_call_can_ask_more_than_once(interactive_server_url: str) -> None:
    first = _waiting(
        call_mcp_tool(interactive_server_url, "plan_trip", {}, offer_elicitation=True)
    )
    assert first.elicitations["answer"].message == "Which city?"
    second = _waiting(
        call_mcp_tool(
            interactive_server_url,
            "plan_trip",
            {},
            offer_elicitation=True,
            input_responses={
                "answer": ElicitResult(action="accept", content={"value": "Oslo"})
            },
            request_state=first.request_state,
        )
    )
    assert second.elicitations["answer"].message == "How many days?"
    done = call_mcp_tool(
        interactive_server_url,
        "plan_trip",
        {},
        offer_elicitation=True,
        input_responses={
            "answer": ElicitResult(action="accept", content={"value": "3"})
        },
        request_state=second.request_state,
    )
    assert _text(done) == "Trip planned: Oslo;3;"


def test_progress_reaches_the_caller_in_order(interactive_server_url: str) -> None:
    progress: list[MCPCallProgress] = []
    result = call_mcp_tool(
        interactive_server_url,
        "count_slowly",
        {"steps": 3, "delay_seconds": 0.05},
        on_progress=progress.append,
    )
    assert _text(result) == "Counted to 3."
    assert [(item.progress, item.total, item.message) for item in progress] == [
        (step, 3, f"Counted {step} of 3") for step in (1, 2, 3)
    ]


def test_a_cancelled_call_tells_the_server(interactive_server_url: str) -> None:
    key = uuid4().hex
    signal = CancellationSignal()
    progress: list[MCPCallProgress] = []

    def cancel_after_first_step(item: MCPCallProgress) -> None:
        progress.append(item)
        signal.cancel()

    status_url = interactive_server_url.removesuffix("/mcp")
    try:
        with pytest.raises(AgentCancelled):
            call_mcp_tool(
                interactive_server_url,
                "count_slowly",
                {"steps": 50, "delay_seconds": 0.1, "key": key},
                cancellation=signal,
                on_progress=cancel_after_first_step,
            )
        assert len(progress) == 1
        deadline = time.monotonic() + 5
        while (
            httpx2.get(f"{status_url}/elicitation-test/cancelled").json().get(key) != 1
        ):
            if time.monotonic() > deadline:
                raise AssertionError("The server never saw the cancellation")
            time.sleep(0.05)  # test-flakes: allow the server handles the cancel async
    finally:
        httpx2.delete(
            f"{status_url}/elicitation-test/cancelled/{key}"
        ).raise_for_status()
    assert key not in httpx2.get(f"{status_url}/elicitation-test/cancelled").json()


def test_a_slow_call_times_out(interactive_server_url: str) -> None:
    with (
        patch("onyx.server.features.mcp.client.MCP_TOOL_CALL_TIMEOUT_SECONDS", 0.3),
        pytest.raises(TimeoutError),
    ):
        call_mcp_tool(
            interactive_server_url,
            "count_slowly",
            {"steps": 1, "delay_seconds": 5},
        )
