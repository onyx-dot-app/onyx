"""
MCP (Model Context Protocol) Client Implementation

This module provides a proper MCP client that follows the JSON-RPC 2.0 specification
and handles connection initialization, session management, and protocol communication.
"""

import json
from collections.abc import Callable, Coroutine, Iterator
from enum import Enum
from typing import Any, Dict, TypeVar

import anyio
from httpx import HTTPStatusError, TransportError
from mcp import ClientSession
from mcp.client.auth import OAuthClientProvider
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamablehttp_client
from mcp.shared._httpx_utils import McpHttpClientFactory
from mcp.types import (
    AudioContent,
    CallToolResult,
    ImageContent,
    InitializeResult,
    PaginatedRequestParams,
    TextResourceContents,
)
from mcp.types import Tool as MCPLibTool
from pydantic import BaseModel, JsonValue

from onyx.configs.app_configs import MCP_TOOL_CALL_TIMEOUT_SECONDS
from onyx.db.enums import MCPTransport
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import AgentCancelled, CancellationSignal
from onyx.server.features.mcp.models import MCPToolListing
from onyx.server.features.mcp.ssrf import mcp_ssrf_httpx_client_factory
from onyx.utils.fleet_telemetry import MCPFailure, count_failure, error_category
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import (
    run_async_sync_no_cancel,
    run_until_cancelled,
)

logger = setup_logger()

T = TypeVar("T", covariant=True)

MCPClientFunction = Callable[[ClientSession], Coroutine[Any, Any, T]]


class MCPMessageType(str, Enum):
    """MCP message types"""

    REQUEST = "request"
    RESPONSE = "response"
    NOTIFICATION = "notification"


class ContentBlockTypes(str, Enum):
    """MCP content block types"""  # Unfortunstely these aren't exposed by the mcp library

    TEXT = "text"
    IMAGE = "image"
    AUDIO = "audio"
    RESOURCE = "resource"
    RESOURCE_LINK = "resource_link"


class MCPMessage(BaseModel):
    """Base MCP message following JSON-RPC 2.0"""

    jsonrpc: str = "2.0"
    method: str | None = None
    params: Dict[str, Any] | None = None
    id: Any | None = None
    result: Any | None = None
    error: Dict[str, Any] | None = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to JSON-RPC message dict"""
        msg: Dict[str, Any] = {"jsonrpc": self.jsonrpc}

        if self.id is not None:
            msg["id"] = self.id

        if self.method is not None:
            msg["method"] = self.method

        if self.params is not None:
            msg["params"] = self.params

        if self.result is not None:
            msg["result"] = self.result

        if self.error is not None:
            msg["error"] = self.error

        return msg


def _create_mcp_client_function_runner(
    function: Callable[[ClientSession], Coroutine[Any, Any, T]],
    server_url: str,
    connection_headers: dict[str, str] | None = None,
    transport: MCPTransport = MCPTransport.STREAMABLE_HTTP,
    auth: OAuthClientProvider | None = None,
    httpx_client_factory: McpHttpClientFactory | None = None,
    **kwargs: Any,
) -> Callable[[], Coroutine[Any, Any, T]]:
    auth_headers = connection_headers or {}
    # WARNING: httpx.Auth with requires_response_body=True (as in the MCP OAuth
    # provider) forces httpx to fully read the response body. That is incompatible
    # with SSE (infinite stream). Avoid passing auth for SSE; rely on headers.
    auth_for_request = auth if transport == MCPTransport.STREAMABLE_HTTP else None

    client_func = (
        streamablehttp_client
        if transport == MCPTransport.STREAMABLE_HTTP
        else sse_client
    )

    async def run_client_function() -> T:
        async with client_func(
            server_url,
            headers=auth_headers,
            auth=auth_for_request,
            httpx_client_factory=httpx_client_factory or mcp_ssrf_httpx_client_factory,
        ) as client_tuple:
            if len(client_tuple) == 3:
                read, write, _ = client_tuple
            elif len(client_tuple) == 2:
                if not isinstance(client_tuple, tuple):
                    raise TypeError("MCP client did not return a tuple.")
                read, write = client_tuple
            else:
                raise ValueError(
                    f"Unexpected number of client tuple elements: {len(client_tuple)}"
                )
            from datetime import timedelta

            async with ClientSession(
                read,
                write,
                read_timeout_seconds=timedelta(seconds=MCP_TOOL_CALL_TIMEOUT_SECONDS),
            ) as session:
                return await function(session, **kwargs)

    return run_client_function


def has_unauthorized_response(error: BaseException) -> bool:
    """Inspect transport exceptions without treating error messages as auth evidence."""
    return _has_status_response(error, frozenset({401}))


def has_auth_rejection_response(error: BaseException) -> bool:
    """Whether the server answered 401 or 403."""
    return _has_status_response(error, frozenset({401, 403}))


def _has_status_response(error: BaseException, statuses: frozenset[int]) -> bool:
    return any(
        isinstance(current, HTTPStatusError)
        and current.response.status_code in statuses
        for current in _chained_errors(error)
    )


def http_status(error: BaseException) -> int | None:
    """The status of the first HTTP response in the error's chain, if any."""
    return next(
        (
            current.response.status_code
            for current in _chained_errors(error)
            if isinstance(current, HTTPStatusError)
        ),
        None,
    )


def is_unreachable_error(error: BaseException) -> bool:
    """Whether the server did not answer: no connection, or no answer in time."""
    return any(
        isinstance(current, (TransportError, TimeoutError))
        for current in _chained_errors(error)
    )


def _chained_errors(error: BaseException) -> Iterator[BaseException]:
    """The error, the errors of its groups, and the errors that caused it."""
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        elif current.__context__ is not None and not current.__suppress_context__:
            pending.append(current.__context__)


def log_exception_group(e: ExceptionGroup) -> Exception | None:
    logger.error(e)
    saved_e = None
    for err in e.exceptions:
        if isinstance(err, ExceptionGroup):
            saved_e = log_exception_group(err) or saved_e
        else:
            logger.error(err)
            saved_e = err

    return saved_e


def _call_mcp_client_function_sync(
    function: Callable[[ClientSession], Coroutine[Any, Any, T]],
    server_url: str,
    connection_headers: dict[str, str] | None = None,
    transport: MCPTransport = MCPTransport.STREAMABLE_HTTP,
    auth: OAuthClientProvider | None = None,
    cancellation: CancellationSignal | None = None,
    **kwargs: Any,
) -> T:
    run_client_function = _create_mcp_client_function_runner(
        function, server_url, connection_headers, transport, auth, **kwargs
    )
    try:
        if cancellation is None:
            return run_async_sync_no_cancel(run_client_function())
        return run_until_cancelled(
            run_client_function(),
            is_cancelled=lambda: cancellation.cancelled,
            on_cancel=cancellation.on_cancel,
            cancellation_error=AgentCancelled,
        )
    except Exception as e:
        logger.error("Failed to call MCP client function: %s", e)
        if isinstance(e, ExceptionGroup):
            original_exception = e
            saved_e = log_exception_group(e)
            if saved_e:
                raise saved_e
            raise original_exception
        raise e


async def call_mcp_client_function_async(
    function: Callable[[ClientSession], Coroutine[Any, Any, T]],
    server_url: str,
    connection_headers: dict[str, str] | None = None,
    transport: MCPTransport = MCPTransport.STREAMABLE_HTTP,
    auth: OAuthClientProvider | None = None,
    httpx_client_factory: McpHttpClientFactory | None = None,
    **kwargs: Any,
) -> T:
    run_client_function = _create_mcp_client_function_runner(
        function,
        server_url,
        connection_headers,
        transport,
        auth,
        httpx_client_factory=httpx_client_factory,
        **kwargs,
    )
    return await run_client_function()


def process_mcp_result(call_tool_result: CallToolResult) -> str:
    """Flatten MCP CallToolResult->text (prefers text content blocks)."""
    parts = []
    media_notices: list[str] = []
    for content_block in call_tool_result.content:
        if content_block.type == ContentBlockTypes.TEXT.value:
            parts.append(content_block.text or "")
        if content_block.type == ContentBlockTypes.RESOURCE.value:
            if isinstance(
                content_block.resource,
                TextResourceContents,
            ):
                parts.append(content_block.resource.text or "")
        if content_block.type == ContentBlockTypes.RESOURCE_LINK.value:
            parts.append(
                f"link: {content_block.uri} title: {content_block.title} description: {content_block.description}"
            )
        if isinstance(content_block, ImageContent | AudioContent):
            media_notices.append(
                f"[{content_block.type} omitted: {content_block.mimeType}]"
            )

    text = "\n\n".join(p for p in parts if p)
    if text:
        return text
    if call_tool_result.structuredContent is not None:
        return json.dumps(call_tool_result.structuredContent)
    return "\n\n".join(media_notices)


def _call_mcp_tool(
    tool_name: str,
    arguments: dict[str, Any],
    meta: dict[str, JsonValue] | None = None,
) -> MCPClientFunction[CallToolResult]:
    async def call_tool(session: ClientSession) -> CallToolResult:
        await session.initialize()
        # python-sdk#3513: an unknown tool makes call_tool fetch tools/list to
        # validate output. Onyx does not rely on that validation, so skip it.
        session._tool_output_schemas[tool_name] = None
        return await session.call_tool(tool_name, arguments, meta=meta)

    return call_tool


def call_mcp_tool(
    server_url: str,
    tool_name: str,
    arguments: dict[str, Any],
    connection_headers: dict[str, str] | None = None,
    transport: MCPTransport = MCPTransport.STREAMABLE_HTTP,
    auth: OAuthClientProvider | None = None,
    cancellation: CancellationSignal | None = None,
    meta: dict[str, JsonValue] | None = None,
) -> CallToolResult:
    """Call a tool until it completes or the caller cancels the request.
    `meta` is the request's MCP _meta."""
    return _call_mcp_client_function_sync(
        _call_mcp_tool(tool_name, arguments, meta),
        server_url,
        connection_headers,
        transport,
        auth,
        cancellation=cancellation,
    )


async def initialize_mcp_client(
    server_url: str,
    connection_headers: dict[str, str] | None = None,
    transport: MCPTransport = MCPTransport.STREAMABLE_HTTP,
    auth: OAuthClientProvider | None = None,
) -> InitializeResult:
    return await call_mcp_client_function_async(
        lambda session: session.initialize(),
        server_url,
        connection_headers,
        transport,
        auth,
    )


# Code mode shows the first line, so a longer text is cut here, before it is
# stored.
MAX_SERVER_INSTRUCTIONS_CHARS = 4_000


# A server that pages its tool list longer than this is broken or hostile.
MAX_TOOL_LIST_PAGES = 100
# Each page has its own read timeout; this bounds the whole list.
MAX_TOOL_LIST_SECONDS = 300


class MCPToolListIncomplete(Exception):
    """The server's tool list could not be read to its end."""


async def _list_all_tools(session: ClientSession) -> list[MCPLibTool]:
    """Every page of ``tools/list``, within MAX_TOOL_LIST_SECONDS. Raises
    instead of returning a partial list, because a sync deletes the saved
    tools that the list leaves out."""
    try:
        with anyio.fail_after(MAX_TOOL_LIST_SECONDS):
            return await _list_pages(session)
    except TimeoutError as error:
        raise MCPToolListIncomplete(
            f"The server's tool list took longer than {MAX_TOOL_LIST_SECONDS} seconds."
        ) from error


async def _list_pages(session: ClientSession) -> list[MCPLibTool]:
    tools: list[MCPLibTool] = []
    cursor: str | None = None
    seen_cursors: set[str] = set()
    for _ in range(MAX_TOOL_LIST_PAGES):
        page = await session.list_tools(
            params=PaginatedRequestParams(cursor=cursor) if cursor is not None else None
        )
        tools.extend(page.tools)
        # Only an absent cursor ends the list: a cursor is opaque, and "" is
        # one.
        cursor = page.nextCursor
        if cursor is None:
            return tools
        if cursor in seen_cursors:
            raise MCPToolListIncomplete(
                f"The server repeated the tool list cursor {cursor!r}."
            )
        seen_cursors.add(cursor)
    raise MCPToolListIncomplete(
        f"The server's tool list has more than {MAX_TOOL_LIST_PAGES} pages."
    )


async def _discover_mcp_tools(session: ClientSession) -> MCPToolListing:
    init_result = await session.initialize()
    tools = await _list_all_tools(session)
    instructions = (init_result.instructions or "").strip()
    return MCPToolListing(
        tools=tools,
        instructions=instructions[:MAX_SERVER_INSTRUCTIONS_CHARS] or None,
    )


def _discovery_failure(error: Exception) -> MCPFailure:
    if has_auth_rejection_response(error):
        return MCPFailure.DISCOVERY_AUTH
    # The tool list deadline raises MCPToolListIncomplete from a TimeoutError.
    if "timeout" in (error_category(error), error_category(error.__cause__ or error)):
        return MCPFailure.DISCOVERY_TIMEOUT
    return MCPFailure.DISCOVERY_ERROR


def discover_mcp_tools(
    server_url: str,
    connection_headers: dict[str, str] | None = None,
    transport: MCPTransport = MCPTransport.STREAMABLE_HTTP,
    auth: OAuthClientProvider | None = None,
) -> MCPToolListing:
    """
    Synchronous wrapper for discovering MCP tools.
    """
    try:
        return _call_mcp_client_function_sync(
            _discover_mcp_tools,
            server_url,
            connection_headers,
            transport,
            auth,
        )
    except Exception as error:
        count_failure(_discovery_failure(error))
        if has_unauthorized_response(error):
            raise OnyxError(
                OnyxErrorCode.UNAUTHENTICATED,
                "MCP authentication failed (401 Unauthorized). Check your authentication settings and try again.",
            ) from error
        raise
