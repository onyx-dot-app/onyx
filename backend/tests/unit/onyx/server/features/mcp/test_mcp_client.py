import asyncio
import json
import threading
from collections.abc import Coroutine
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp import ClientSession
from mcp.types import (
    AudioContent,
    CallToolRequest,
    CallToolResult,
    EmbeddedResource,
    ImageContent,
    TextContent,
    TextResourceContents,
)
from pydantic import JsonValue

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
    from httpx import HTTPStatusError, Request, Response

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
    from httpx import HTTPStatusError, Request, Response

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
    from httpx import HTTPStatusError, Request, Response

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
        content=[TextContent(type="text", text="Tool request failed")], isError=True
    )
    session = AsyncMock(spec=ClientSession)
    session._tool_output_schemas = {}
    session.call_tool.return_value = result

    received = asyncio.run(client._call_mcp_tool("lookup", {"id": 1})(session))

    assert received is result
    session.initialize.assert_awaited_once()
    session.call_tool.assert_awaited_once_with("lookup", {"id": 1}, meta=None)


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
    assert isinstance(request.root, CallToolRequest)


def test_call_tool_sends_meta_in_the_request() -> None:
    session = ClientSession(MagicMock(), MagicMock())
    session.initialize = AsyncMock()
    session.send_request = AsyncMock(return_value=CallToolResult(content=[]))
    meta: dict[str, JsonValue] = {"onyx": {"chat_session_id": "abc", "files": []}}

    asyncio.run(client._call_mcp_tool("lookup", {"id": 1}, meta=meta)(session))

    request = session.send_request.await_args_list[0].args[0]
    wire = request.model_dump(by_alias=True, mode="json", exclude_none=True)
    assert wire["params"]["_meta"] == meta


@pytest.mark.parametrize(
    "media",
    [
        ImageContent(type="image", mimeType="image/png", data="aGVsbG8="),
        AudioContent(type="audio", mimeType="audio/wav", data="aGVsbG8="),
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
        result.structuredContent = {"answer": "secondary"}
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
        result.structuredContent = payload
    else:
        if readable == "empty_text":
            result.content.append(TextContent(type="text", text=""))
        expected = f"[{media.type} omitted: {media.mimeType}]"

    actual = client.process_mcp_result(result)

    assert actual == expected
    if readable not in ("none", "empty_text"):
        assert json.loads(actual) == payload


def test_discover_mcp_tools_follows_next_cursor() -> None:
    from mcp.types import ListToolsResult, Tool

    def page(name: str, next_cursor: str | None) -> ListToolsResult:
        return ListToolsResult(
            tools=[Tool(name=name, inputSchema={"type": "object"})],
            nextCursor=next_cursor,
        )

    session = MagicMock(spec=ClientSession)
    session.initialize = AsyncMock(return_value=MagicMock())
    session.list_tools = AsyncMock(
        side_effect=[page("a", ""), page("b", "p3"), page("c", None)]
    )

    tools = asyncio.run(client._discover_mcp_tools(session))

    assert [tool.name for tool in tools] == ["a", "b", "c"]
    sent = [
        params.cursor if (params := call.kwargs.get("params")) else None
        for call in session.list_tools.await_args_list
    ]
    assert sent == [None, "", "p3"]


def test_discover_mcp_tools_stops_on_repeated_cursor() -> None:
    from mcp.types import ListToolsResult, Tool

    session = MagicMock(spec=ClientSession)
    session.initialize = AsyncMock(return_value=MagicMock())
    session.list_tools = AsyncMock(
        return_value=ListToolsResult(
            tools=[Tool(name="a", inputSchema={"type": "object"})],
            nextCursor="same",
        )
    )

    tools = asyncio.run(client._discover_mcp_tools(session))

    assert [tool.name for tool in tools] == ["a", "a"]
    assert session.list_tools.await_count == 2
