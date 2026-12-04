import asyncio
import json
import threading
from collections.abc import Callable, Coroutine
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx2
import pytest
from mcp import ClientSession, MCPError
from mcp.types import (
    REQUEST_TIMEOUT,
    AudioContent,
    CallToolRequest,
    CallToolResult,
    EmbeddedResource,
    ImageContent,
    TextContent,
    TextResourceContents,
)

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
def test_discovery_reports_unauthorized_without_upstream_secrets(
    monkeypatch: pytest.MonkeyPatch,
    nested: bool,
) -> None:
    from httpx2 import HTTPStatusError, Request, Response

    from onyx.error_handling.error_codes import OnyxErrorCode
    from onyx.error_handling.exceptions import OnyxError

    request = Request(
        "POST",
        "https://mcp.example.com/?token=private",
        headers={"Authorization": "Bearer private"},
    )
    upstream = HTTPStatusError(
        "private upstream response",
        request=request,
        response=Response(401, request=request),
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
    with pytest.raises(OnyxError) as error:
        client.discover_mcp_tools("https://mcp.example.com/mcp")
    assert error.value.error_code == OnyxErrorCode.UNAUTHENTICATED
    assert "401 Unauthorized" in str(error.value)
    assert "private" not in str(error.value)


@pytest.mark.parametrize("status", [403, 404, 500])
def test_discovery_preserves_non_authentication_failures(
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


def test_call_tool_preserves_server_error_flag() -> None:
    result = CallToolResult(
        content=[TextContent(type="text", text="Tool request failed")], is_error=True
    )
    session = AsyncMock(spec=ClientSession)
    session._tool_output_schemas = {}
    session.call_tool.return_value = result

    received = asyncio.run(client._call_mcp_tool("lookup", {"id": 1})(session))

    assert received is result
    # The runner negotiates the protocol version before the call.
    session.initialize.assert_not_awaited()
    session.call_tool.assert_awaited_once_with("lookup", {"id": 1})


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
    session = ClientSession(MagicMock(), MagicMock())
    session.initialize = AsyncMock()
    session.send_request = AsyncMock(return_value=CallToolResult(content=[]))

    result = asyncio.run(client._call_mcp_tool("lookup", {"id": 1})(session))

    assert result == CallToolResult(content=[])
    session.send_request.assert_awaited_once()
    request = session.send_request.await_args_list[0].args[0]
    assert isinstance(request, CallToolRequest)


@pytest.mark.parametrize(
    "media",
    [
        ImageContent(type="image", mime_type="image/png", data="aGVsbG8="),
        AudioContent(type="audio", mime_type="audio/wav", data="aGVsbG8="),
    ],
)
@pytest.mark.parametrize(
    "readable", ["none", "empty_text", "text", "resource", "structured"]
)
def test_media_notice_is_only_a_fallback(
    media: ImageContent | AudioContent, readable: str
) -> None:
    result = CallToolResult(content=[media])
    payload = {"answer": 42}
    expected = json.dumps(payload)
    if readable == "text":
        result.content.append(TextContent(type="text", text=expected))
        result.structured_content = {"answer": "secondary"}
    elif readable == "resource":
        result.content.append(
            EmbeddedResource(
                type="resource",
                resource=TextResourceContents(
                    uri="https://example.com/result", text=expected
                ),
            )
        )
    elif readable == "structured":
        result.structured_content = payload
    else:
        if readable == "empty_text":
            result.content.append(TextContent(type="text", text=""))
        expected = f"[{media.type} omitted: {media.mime_type}]"

    actual = client.process_mcp_result(result)

    assert actual == expected
    if readable not in ("none", "empty_text"):
        assert json.loads(actual) == payload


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
