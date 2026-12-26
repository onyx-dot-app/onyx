import asyncio
import json
import threading
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx2
import pytest
from mcp import ClientSession, MCPError
from mcp.types import (
    REQUEST_TIMEOUT,
    CallToolRequest,
    ElicitResult,
    InputRequiredResult,
    TextContent,
)
from mcp.types.version import LATEST_MODERN_VERSION
from pydantic import JsonValue

from onyx.db.enums import MCPTransport
from onyx.llm.cancellation import AgentCancelled, CancellationSignal
from onyx.server.features.mcp import client
from onyx.server.features.mcp.oauth import MCPReauthenticationRequired


def test_sync_client_unwraps_nested_reauthentication_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reauthentication_required = MCPReauthenticationRequired()

    def raise_nested_error(coroutine: Coroutine[Any, Any, object]) -> object:
        coroutine.close()
        raise ExceptionGroup(
            "transport cleanup",
            [ExceptionGroup("request failed", [reauthentication_required])],
        )

    async def operation(_session: ClientSession) -> None:
        raise AssertionError("transport should fail before opening a session")

    monkeypatch.setattr(client, "run_async_sync_no_cancel", raise_nested_error)

    with pytest.raises(MCPReauthenticationRequired) as exc_info:
        client._call_mcp_client_function_sync(
            operation,
            "https://mcp.example.com/mcp",
        )

    assert exc_info.value is reauthentication_required


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("status", [401, 403])
def test_adding_an_mcp_server_that_refuses_the_sign_in_is_not_an_onyx_401(
    monkeypatch: pytest.MonkeyPatch, status: int, nested: bool
) -> None:
    from httpx2 import HTTPStatusError, Request, Response

    from onyx.db.models import User
    from onyx.error_handling.error_codes import OnyxErrorCode
    from onyx.error_handling.exceptions import OnyxError
    from onyx.integrations import service

    request = Request(
        "POST",
        "https://mcp.example.com/mcp?token=private",
        headers={"Authorization": "Bearer private"},
    )
    upstream = HTTPStatusError(
        "private upstream response",
        request=request,
        response=Response(status, request=request),
    )

    def fail(coroutine: Coroutine[Any, Any, object]) -> object:
        coroutine.close()
        if nested:
            raise ExceptionGroup(
                "transport",
                [ExceptionGroup("request", [upstream]), ValueError("cleanup private")],
            )
        raise upstream

    monkeypatch.setattr(client, "run_async_sync_no_cancel", fail)
    user = MagicMock(spec=User)
    user.email = "admin@example.com"
    with pytest.raises(OnyxError) as error:
        service._discover_new_server(
            "Tracker",
            "https://mcp.example.com/mcp",
            MCPTransport.STREAMABLE_HTTP,
            None,
            user,
        )
    assert error.value.error_code == OnyxErrorCode.CREDENTIAL_INVALID
    assert error.value.status_code == 400
    assert "Tracker refused the sign-in" in error.value.detail
    assert "private" not in error.value.detail


def test_a_refused_sign_in_keeps_the_reason_of_the_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from httpx2 import HTTPStatusError, Request, Response

    from onyx.db.models import User
    from onyx.error_handling.error_codes import OnyxErrorCode
    from onyx.error_handling.exceptions import OnyxError
    from onyx.integrations import service

    request = Request("POST", "https://mcp.example.com/mcp")
    upstream = HTTPStatusError(
        "refused",
        request=request,
        response=Response(
            403,
            request=request,
            headers={
                "WWW-Authenticate": 'Bearer error_description="App not installed"'
            },
        ),
    )

    def fail(coroutine: Coroutine[Any, Any, object]) -> object:
        coroutine.close()
        raise upstream

    monkeypatch.setattr(client, "run_async_sync_no_cancel", fail)
    user = MagicMock(spec=User)
    user.email = "admin@example.com"
    with pytest.raises(OnyxError) as error:
        service._discover_new_server(
            "Tracker",
            "https://mcp.example.com/mcp",
            MCPTransport.STREAMABLE_HTTP,
            None,
            user,
        )
    assert error.value.error_code == OnyxErrorCode.CREDENTIAL_INVALID
    assert error.value.detail.endswith("Error from Tracker: App not installed")


@pytest.mark.parametrize("status", [401, 403, 404, 500])
def test_discovery_raises_the_server_failure_unchanged(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
) -> None:
    from httpx2 import HTTPStatusError, Request, Response

    request = Request("POST", "https://mcp.example.com")
    upstream = HTTPStatusError(
        "upstream", request=request, response=Response(status, request=request)
    )

    def fail(coroutine: Coroutine[Any, Any, object]) -> object:
        coroutine.close()
        raise upstream

    monkeypatch.setattr(client, "run_async_sync_no_cancel", fail)
    with pytest.raises(HTTPStatusError) as error:
        client.discover_mcp_tools("https://mcp.example.com")
    assert error.value is upstream


def test_runtime_keeps_raw_unauthorized_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from httpx2 import HTTPStatusError, Request, Response

    request = Request("POST", "https://mcp.example.com")
    upstream = HTTPStatusError(
        "upstream", request=request, response=Response(401, request=request)
    )

    def fail(coroutine: Coroutine[Any, Any, object]) -> object:
        coroutine.close()
        raise upstream

    async def operation(_session: ClientSession) -> None:
        raise AssertionError("Transport fails first")

    monkeypatch.setattr(client, "run_async_sync_no_cancel", fail)
    with pytest.raises(HTTPStatusError) as error:
        client._call_mcp_client_function_sync(operation, "https://mcp.example.com")
    assert error.value is upstream
    assert client.has_unauthorized_response(error.value)


def test_cancellation_stops_a_running_call(monkeypatch: pytest.MonkeyPatch) -> None:
    cancellation = CancellationSignal()
    stopped = threading.Event()
    started = threading.Event()

    async def slow_call() -> None:
        try:
            started.set()
            await asyncio.sleep(30)
        finally:
            stopped.set()

    async def operation(_session: ClientSession) -> None:
        raise AssertionError("the runner is replaced")

    monkeypatch.setattr(
        client,
        "_create_mcp_client_function_runner",
        lambda *_args, **_kwargs: slow_call,
    )

    def stop_running_request() -> None:
        if started.wait(5):
            cancellation.cancel()

    stopper = threading.Thread(target=stop_running_request)
    stopper.start()
    with pytest.raises(AgentCancelled):
        client._call_mcp_client_function_sync(
            operation, "https://mcp.example.com/mcp", cancellation=cancellation
        )
    stopper.join(5)
    assert not stopper.is_alive()
    assert stopped.is_set()
    assert not cancellation._callbacks


def test_call_tool_does_not_fetch_tools_list() -> None:
    result = client.MCPCallResult(
        content=[TextContent(type="text", text="Tool request failed")], is_error=True
    )
    session = ClientSession(MagicMock(), MagicMock())
    session.initialize = AsyncMock()
    session.send_request = AsyncMock(return_value=result)

    received = asyncio.run(client._call_mcp_tool("lookup", {"id": 1})(session))

    assert received is result
    session.send_request.assert_awaited_once()
    # The runner negotiates the protocol version before the call.
    session.initialize.assert_not_awaited()
    request, result_type = session.send_request.await_args_list[0].args
    assert isinstance(request, CallToolRequest)
    assert request.params.name == "lookup"
    assert result_type is client._CALL_RESULT


def _mock_server_factory(
    answer: Callable[[httpx2.Request], httpx2.Response],
) -> Callable[..., httpx2.AsyncClient]:
    def factory(
        headers: dict[str, str] | None = None,
        timeout: httpx2.Timeout | None = None,
        auth: httpx2.Auth | None = None,
    ) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            headers=headers,
            timeout=timeout or httpx2.Timeout(5),
            auth=auth,
            transport=httpx2.MockTransport(answer),
        )

    return factory


async def _list_tools(session: ClientSession) -> object:
    await session.initialize()
    return await session.list_tools()


@pytest.mark.parametrize("status", [401, 403])
def test_http_auth_rejection_keeps_its_status(status: int) -> None:
    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.method == "POST":
            return httpx2.Response(status, request=request)
        return httpx2.Response(405, request=request)

    with pytest.raises(Exception) as error:
        asyncio.run(
            client.call_mcp_client_function_async(
                _list_tools,
                "https://mcp.example.com/mcp",
                httpx_client_factory=_mock_server_factory(answer),
            )
        )

    assert client.http_status(error.value) == status
    assert client.has_auth_rejection_response(error.value)
    assert client.has_unauthorized_response(error.value) is (status == 401)


def test_discovery_stops_reading_a_huge_tool_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A member can add any server URL, so tool discovery must not read an
    unbounded tool list into memory."""
    sent = [0]
    chunk = b" " * (1024 * 1024)

    class HugeBody(httpx2.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for _ in range(48):
                sent[0] += len(chunk)
                yield chunk

    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.method != "POST":
            return httpx2.Response(405, request=request)
        message = json.loads(request.content)
        if "id" not in message:
            return httpx2.Response(202, request=request)
        if message["method"] == "tools/list":
            return httpx2.Response(
                200,
                headers={"content-type": "application/json"},
                stream=HugeBody(),
                request=request,
            )
        reply: dict[str, object] = {"jsonrpc": "2.0", "id": message["id"]}
        if message["method"] == "initialize":
            reply["result"] = {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "Huge", "version": "1"},
            }
        else:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        return httpx2.Response(200, json=reply, request=request)

    monkeypatch.setattr(
        client, "mcp_ssrf_httpx_client_factory", _mock_server_factory(answer)
    )

    with pytest.raises(client.MCPToolListIncomplete, match="larger than 16 MB"):
        client.discover_mcp_tools("https://huge.example.com/mcp")
    assert sent[0] <= client.MAX_TOOL_LIST_BYTES + len(chunk)


def test_server_timeout_reads_as_timeout() -> None:
    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.method != "POST":
            return httpx2.Response(405, request=request)
        message = json.loads(request.content)
        return httpx2.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": {"code": -32001, "message": "Request timed out"},
            },
            request=request,
        )

    with pytest.raises(TimeoutError):
        asyncio.run(
            client.call_mcp_client_function_async(
                _list_tools,
                "https://mcp.example.com/mcp",
                httpx_client_factory=_mock_server_factory(answer),
            )
        )


def test_a_json_rpc_error_in_a_4xx_answer_reaches_the_caller() -> None:
    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.method != "POST":
            return httpx2.Response(405, request=request)
        message = json.loads(request.content)
        if message["method"] != "tools/list":
            return _initialize_answer(message, request)
        return httpx2.Response(
            400,
            json={
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": {"code": -32602, "message": "cursor is invalid"},
            },
            request=request,
        )

    with pytest.raises(Exception) as error:
        asyncio.run(
            client.call_mcp_client_function_async(
                _list_tools,
                "https://mcp.example.com/mcp",
                httpx_client_factory=_mock_server_factory(answer),
            )
        )

    [mcp_error] = [
        item
        for item in client._chained_errors(error.value)
        if isinstance(item, MCPError)
    ]
    assert mcp_error.message == "cursor is invalid"
    assert client.http_status(error.value) is None


def _initialize_answer(
    message: dict[str, Any], request: httpx2.Request
) -> httpx2.Response:
    if "id" not in message:
        return httpx2.Response(202, request=request)
    return httpx2.Response(
        200,
        json={
            "jsonrpc": "2.0",
            "id": message["id"],
            "result": {
                "protocolVersion": "2025-11-25",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "Test", "version": "1"},
            },
        },
        request=request,
    )


def test_an_auth_rejection_wins_over_a_later_timeout() -> None:
    request = httpx2.Request("POST", "https://mcp.example.com/sse/messages")
    rejected = httpx2.Response(401, request=request)
    timeout = MCPError(code=REQUEST_TIMEOUT, message="Request 'tools/list' timed out")

    transport_error = client._transport_error(timeout, [rejected])

    assert isinstance(transport_error, httpx2.HTTPStatusError)
    assert client.has_unauthorized_response(transport_error)


def test_the_listing_is_fresh_only_while_every_page_is() -> None:
    from mcp.types import ListToolsResult

    from onyx.server.features.mcp.client import _listing_ttl_seconds

    def page(ttl_ms: int | None) -> ListToolsResult:
        if ttl_ms is None:
            return ListToolsResult(tools=[])
        return ListToolsResult(tools=[], ttl_ms=ttl_ms, cache_scope="public")

    assert _listing_ttl_seconds([page(86_400_000), page(7_200_000)]) == 7200
    assert _listing_ttl_seconds([page(86_400_000), page(None)]) is None


def test_call_tool_sends_meta_in_the_request() -> None:
    session = ClientSession(MagicMock(), MagicMock())
    session.initialize = AsyncMock()
    session.send_request = AsyncMock(return_value=client.MCPCallResult(content=[]))
    meta: dict[str, JsonValue] = {"onyx": {"chat_session_id": "abc", "files": []}}

    asyncio.run(client._call_mcp_tool("lookup", {"id": 1}, meta=meta)(session))

    request = session.send_request.await_args_list[0].args[0]
    wire = request.model_dump(by_alias=True, mode="json", exclude_none=True)
    assert wire["params"]["_meta"] == meta


async def _negotiated_version(session: ClientSession) -> str | None:
    return session.protocol_version


def _connect(answer: Callable[[httpx2.Request], Any]) -> str | None:
    return asyncio.run(
        client.call_mcp_client_function_async(
            _negotiated_version,
            "https://mcp.example.com/mcp",
            httpx_client_factory=_mock_server_factory(answer),
        )
    )


def _discover_answer(
    message: dict[str, Any], request: httpx2.Request
) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "jsonrpc": "2.0",
            "id": message["id"],
            "result": {
                "supportedVersions": ["2026-07-28"],
                "capabilities": {"tools": {}},
                "resultType": "complete",
                "ttlMs": 0,
                "cacheScope": "public",
            },
        },
        request=request,
    )


def test_a_server_that_ignores_discover_is_probed_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mcp.client import session as sdk_session

    monkeypatch.setattr(sdk_session, "DISCOVER_TIMEOUT_SECONDS", 0.2)
    methods: list[str] = []

    async def answer(request: httpx2.Request) -> httpx2.Response:
        if request.method != "POST":
            return httpx2.Response(405, request=request)
        message = json.loads(request.content)
        methods.append(message["method"])
        if message["method"] == "server/discover":
            await asyncio.Event().wait()
        return _initialize_answer(message, request)

    assert _connect(answer) == "2025-11-25"
    assert _connect(answer) == "2025-11-25"

    assert methods.count("server/discover") == 1
    assert methods.count("initialize") == 2


def test_a_known_legacy_server_that_moved_to_2026_07_28_is_probed_again(
    known_legacy_servers: set[Any],
) -> None:
    modern = False
    methods: list[str] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.method != "POST":
            return httpx2.Response(405, request=request)
        message = json.loads(request.content)
        methods.append(message["method"])
        if not modern:
            if message["method"] == "server/discover":
                return httpx2.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": message["id"],
                        "error": {"code": -32601, "message": "Method not found"},
                    },
                    request=request,
                )
            return _initialize_answer(message, request)
        if message["method"] == "server/discover":
            return _discover_answer(message, request)
        return httpx2.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": {
                    "code": -32022,
                    "message": "Unsupported protocol version",
                    "data": {
                        "supported": ["2026-07-28"],
                        "requested": "2025-11-25",
                    },
                },
            },
            request=request,
        )

    assert _connect(answer) == "2025-11-25"
    assert known_legacy_servers

    modern = True
    methods.clear()
    assert _connect(answer) == "2026-07-28"
    assert methods == ["initialize", "server/discover"]
    assert not known_legacy_servers


def test_an_auth_rejection_keeps_the_legacy_verdict(
    known_legacy_servers: set[Any],
) -> None:
    server_key = (MCPTransport.STREAMABLE_HTTP, "https://mcp.example.com/mcp")
    known_legacy_servers.add(server_key)
    methods: list[str] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.method != "POST":
            return httpx2.Response(405, request=request)
        methods.append(json.loads(request.content)["method"])
        return httpx2.Response(401, request=request)

    with pytest.raises(httpx2.HTTPStatusError):
        _connect(answer)

    assert methods == ["initialize"]
    assert server_key in known_legacy_servers


@pytest.mark.parametrize(
    ("version", "declared"),
    [(LATEST_MODERN_VERSION, {"elicitation": {"form": {}}}), ("2025-11-25", {})],
    ids=["2026-07-28", "older"],
)
def test_form_elicitation_is_declared_on_2026_connections_only(
    version: str, declared: dict[str, object]
) -> None:
    session = client._FormElicitationSession(MagicMock(), MagicMock())

    capabilities = session._build_capabilities(version)

    assert capabilities.model_dump(exclude_none=True) == declared


def _modern_server(
    methods: list[str], *, ttl_ms: int, cache_scope: str
) -> Callable[[httpx2.Request], httpx2.Response]:
    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.method != "POST":
            return httpx2.Response(405, request=request)
        message = json.loads(request.content)
        methods.append(message["method"])
        response = _discover_answer(message, request)
        result = json.loads(response.content)
        result["result"].update({"ttlMs": ttl_ms, "cacheScope": cache_scope})
        return httpx2.Response(200, json=result, request=request)

    return answer


@pytest.mark.parametrize(
    ("ttl_ms", "cache_scope", "probes"),
    [(60_000, "public", 1), (0, "public", 2), (60_000, "private", 2)],
    ids=["public answer", "no ttl", "private answer"],
)
def test_a_2026_server_is_probed_once_while_its_public_answer_lasts(
    ttl_ms: int, cache_scope: str, probes: int
) -> None:
    methods: list[str] = []
    answer = _modern_server(methods, ttl_ms=ttl_ms, cache_scope=cache_scope)

    assert _connect(answer) == "2026-07-28"
    assert _connect(answer) == "2026-07-28"

    assert methods.count("server/discover") == probes


def test_a_form_answer_reads_as_input_required() -> None:
    form = client._CALL_RESULT.validate_python(
        {
            "resultType": "input_required",
            "inputRequests": {
                "confirm": {
                    "method": "elicitation/create",
                    "params": {
                        "mode": "form",
                        "message": "Send it?",
                        "requestedSchema": {"type": "object", "properties": {}},
                    },
                }
            },
            "requestState": "sealed",
        }
    )
    done = client._CALL_RESULT.validate_python(
        {"content": [{"type": "text", "text": "Sent."}]}
    )

    assert isinstance(form, InputRequiredResult)
    assert form.request_state == "sealed"
    assert isinstance(done, client.MCPCallResult)


def test_a_retry_sends_the_answer_and_the_request_state() -> None:
    session = ClientSession(MagicMock(), MagicMock())
    session.send_request = AsyncMock(return_value=client.MCPCallResult(content=[]))

    asyncio.run(
        client._call_mcp_tool(
            "send_message",
            {"to": "a"},
            input_responses={"confirm": ElicitResult(action="decline")},
            request_state="sealed",
        )(session)
    )

    request = session.send_request.await_args_list[0].args[0]
    wire = request.model_dump(by_alias=True, mode="json", exclude_none=True)
    assert wire["params"]["requestState"] == "sealed"
    assert wire["params"]["inputResponses"] == {"confirm": {"action": "decline"}}


_SLACK_REFUSAL = (
    "App is not enabled for Slack MCP server access. Please enable it here: "
    "https://api.slack.com/apps/A123/app-assistant"
)


def _refusing_server(
    status: int, body: dict[str, Any] | None, headers: dict[str, str] | None = None
) -> Callable[[httpx2.Request], httpx2.Response]:
    """A server that answers each JSON-RPC request with ``status`` and
    ``body``; a body with an ``error`` object answers as a JSON-RPC error."""

    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.method != "POST":
            return httpx2.Response(405, request=request)
        message = json.loads(request.content)
        if "id" not in message:
            return httpx2.Response(202, request=request)
        content = body
        if body is not None and isinstance(body.get("error"), dict):
            content = {"jsonrpc": "2.0", "id": message["id"], **body}
        return httpx2.Response(
            status, json=content, headers=headers or {}, request=request
        )

    return answer


@pytest.mark.parametrize(
    ("status", "body", "headers", "message", "refusal"),
    [
        (
            200,
            {"error": {"code": -32600, "message": _SLACK_REFUSAL}},
            None,
            _SLACK_REFUSAL,
            True,
        ),
        (
            400,
            {"error": {"code": -32602, "message": "Bad\n  request"}},
            None,
            "Bad request",
            True,
        ),
        (
            403,
            {"error": "access_denied", "error_description": "The app is not installed"},
            None,
            "The app is not installed",
            True,
        ),
        (
            401,
            None,
            {
                "WWW-Authenticate": 'Bearer error="invalid_token", '
                'error_description="The token was revoked"'
            },
            "The token was revoked",
            True,
        ),
        (429, {"message": "Slow down"}, None, "Slow down", False),
        (
            408,
            {"error": {"code": -32600, "message": "Request timeout"}},
            None,
            "Request timeout",
            False,
        ),
        (
            401,
            {"message": "The app is not installed"},
            {"WWW-Authenticate": 'Bearer error_description=" "'},
            "The app is not installed",
            True,
        ),
        (403, {"error": "access_denied"}, None, None, True),
        (
            503,
            {"error": {"code": -32600, "message": "Service unavailable"}},
            None,
            "Service unavailable",
            False,
        ),
        (
            200,
            {"error": {"code": -32000, "message": "Server busy"}},
            None,
            "Server busy",
            False,
        ),
        (
            200,
            {"error": {"code": -32603, "message": "Internal error"}},
            None,
            "Internal error",
            False,
        ),
        (500, None, None, None, False),
    ],
)
def test_the_reason_of_a_refusing_server_reaches_the_caller(
    status: int,
    body: dict[str, Any] | None,
    headers: dict[str, str] | None,
    message: str | None,
    refusal: bool,
) -> None:
    with pytest.raises(Exception) as error:
        asyncio.run(
            client.call_mcp_client_function_async(
                _list_tools,
                "https://refusing.example.com/mcp",
                httpx_client_factory=_mock_server_factory(
                    _refusing_server(status, body, headers)
                ),
            )
        )

    assert client.server_message(error.value) == message
    assert client.is_server_refusal(error.value) is refusal


def test_a_long_server_reason_is_cut() -> None:
    error = MCPError(code=-32600, message="x" * 1000)

    reason = client.server_message(error)

    assert reason is not None
    assert len(reason) == client.MAX_SERVER_MESSAGE_CHARS
    assert reason.endswith("…")


def test_a_deeply_nested_error_body_gives_no_reason() -> None:
    request = httpx2.Request("POST", "https://mcp.example.com/mcp")
    response = httpx2.Response(
        400,
        content=b"[" * 100_000 + b"]" * 100_000,
        headers={"content-type": "application/json"},
        request=request,
    )
    error = httpx2.HTTPStatusError("bad", request=request, response=response)

    assert client.server_message(error) is None
