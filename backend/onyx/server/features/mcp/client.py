"""
MCP (Model Context Protocol) Client Implementation

This module provides a proper MCP client that follows the JSON-RPC 2.0 specification
and handles connection initialization, session management, and protocol communication.
"""

import re
import time
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from contextlib import AsyncExitStack, asynccontextmanager
from enum import Enum
from types import TracebackType
from typing import Annotated, Any, Dict, Self, TypeVar, cast

import anyio
import mcp.client.sse as mcp_sse
from httpx2 import (
    URL,
    AsyncClient,
    Auth,
    EventSource,
    HTTPStatusError,
    Response,
    StreamError,
    Timeout,
    TransportError,
)
from mcp import Client, ClientSession
from mcp.client._transport import ReadStream, TransportStreams
from mcp.client.auth import OAuthClientProvider
from mcp.client.auth.utils import extract_field_from_www_auth
from mcp.client.client import ConnectMode
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import McpHttpClientFactory, redirect_location
from mcp.shared.exceptions import MCPError
from mcp.shared.message import SessionMessage
from mcp.types import (
    HEADER_MISMATCH,
    INTERNAL_ERROR,
    INVALID_REQUEST,
    PARSE_ERROR,
    REQUEST_TIMEOUT,
    CallToolRequest,
    CallToolRequestParams,
    ClientCapabilities,
    DiscoverResult,
    ElicitationCapability,
    FormElicitationCapability,
    Implementation,
    InputRequiredResult,
    InputResponses,
    JSONRPCResponse,
    ListToolsResult,
    PaginatedRequestParams,
    RequestParamsMeta,
)
from mcp.types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import BaseModel, Discriminator, JsonValue, Tag, TypeAdapter

from onyx import __version__
from onyx.configs.app_configs import MCP_TOOL_CALL_TIMEOUT_SECONDS
from onyx.db.enums import MCPTransport
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import AgentCancelled, CancellationSignal
from onyx.server.features.mcp.models import (
    REMOTE_MCP_TRANSPORTS,
    STASHED_STRUCTURED_CONTENT_KEY,
    UNSUPPORTED_TRANSPORT_MESSAGE,
    MCPCallResult,
    MCPToolListing,
)
from onyx.server.features.mcp.ssrf import ResponseBudget, mcp_ssrf_httpx_client_factory
from onyx.utils.fleet_telemetry import MCPFailure, count_failure, error_category
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import (
    run_async_sync_no_cancel,
    run_until_cancelled,
)

logger = setup_logger()

T = TypeVar("T", covariant=True)

MCPClientFunction = Callable[[ClientSession], Coroutine[Any, Any, T]]

# The SDK default is 1 MiB. Onyx truncates tool output after it arrives.
MAX_SSE_EVENT_SIZE_BYTES = 64 * 1024 * 1024

# sse_client has no size setting (streamable_http_client has one), so the
# legacy SSE transport gets the same limit through the helper it calls.
_sdk_sse_within_origin = mcp_sse.sse_within_origin


@asynccontextmanager
async def _sse_within_origin(
    client: AsyncClient,
    url: URL | str,
    *,
    headers: dict[str, str] | None = None,
    max_event_size: int | None = MAX_SSE_EVENT_SIZE_BYTES,
) -> AsyncIterator[EventSource]:
    async with _sdk_sse_within_origin(
        client, url, headers=headers, max_event_size=max_event_size
    ) as event_source:
        yield event_source


mcp_sse.sse_within_origin = _sse_within_origin

ONYX_MCP_CLIENT_INFO = Implementation(name="onyx", version=__version__)


class MCPMessageType(str, Enum):
    """MCP message types"""

    REQUEST = "request"
    RESPONSE = "response"
    NOTIFICATION = "notification"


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


class _StructuredContentStash(ReadStream[SessionMessage | Exception]):
    """The transport's read stream, with a ``structuredContent`` that is not
    an object moved aside. The SDK checks a result against the schema of the
    negotiated version, and before 2026-07-28 that schema allows only an
    object. Onyx accepts any JSON value; ``MCPCallResult`` restores it."""

    def __init__(self, inner: ReadStream[SessionMessage | Exception]) -> None:
        self._inner = inner

    @staticmethod
    def _stash(item: SessionMessage | Exception) -> SessionMessage | Exception:
        if isinstance(item, SessionMessage) and isinstance(
            item.message, JSONRPCResponse
        ):
            result = item.message.result
            value = result.get("structuredContent")
            if value is not None and not isinstance(value, dict):
                result[STASHED_STRUCTURED_CONTENT_KEY] = result.pop("structuredContent")
        return item

    async def receive(self) -> SessionMessage | Exception:
        return self._stash(await self._inner.receive())

    async def aclose(self) -> None:
        await self._inner.aclose()

    def __aiter__(self) -> "_StructuredContentStash":
        return self

    async def __anext__(self) -> SessionMessage | Exception:
        return self._stash(await self._inner.__anext__())

    async def __aenter__(self) -> Self:
        await self._inner.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool | None:
        return await self._inner.__aexit__(exc_type, exc_val, exc_tb)


class _FormElicitationSession(ClientSession):
    """Declares form elicitation on 2026-07-28 connections only. There a
    tool call returns its form (InputRequiredResult) and MCPTool asks the
    user; an older server keeps the session requests that it gets today.
    The SDK declares URL elicitation too with its callback, so the
    declaration is made here."""

    def _build_capabilities(self, version: str) -> ClientCapabilities:
        capabilities = super()._build_capabilities(version)
        if version in MODERN_PROTOCOL_VERSIONS:
            capabilities.elicitation = ElicitationCapability(
                form=FormElicitationCapability()
            )
        return capabilities


class _FormElicitationClient(Client):
    """The SDK Client with `_FormElicitationSession` sessions."""

    async def _build_session(self, exit_stack: AsyncExitStack) -> ClientSession:
        session = await super()._build_session(exit_stack)
        # The SDK builds a plain ClientSession; this subclass only adds the
        # form elicitation declaration.
        session.__class__ = _FormElicitationSession
        return session


def _create_mcp_client_function_runner(
    function: Callable[[ClientSession], Coroutine[Any, Any, T]],
    server_url: str,
    connection_headers: dict[str, str] | None = None,
    transport: MCPTransport = MCPTransport.STREAMABLE_HTTP,
    auth: OAuthClientProvider | None = None,
    httpx_client_factory: McpHttpClientFactory | None = None,
    **kwargs: Any,
) -> Callable[[], Coroutine[Any, Any, T]]:
    if transport not in REMOTE_MCP_TRANSPORTS:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, UNSUPPORTED_TRANSPORT_MESSAGE)
    auth_headers = connection_headers or {}
    client_factory = httpx_client_factory or mcp_ssrf_httpx_client_factory
    # The SDK turns an HTTP error answer into an MCPError without its status.
    # Keep the last answer to a JSON-RPC POST so callers can still see a
    # 401 or 403.
    last_rpc_response: list[Response] = []

    async def record_rpc_response(response: Response) -> None:
        request = response.request
        if request.method == "POST" and request.headers.get(
            "content-type", ""
        ).startswith("application/json"):
            last_rpc_response[:] = [response]

    def tracked_client_factory(
        headers: dict[str, str] | None = None,
        timeout: Timeout | None = None,
        auth: Auth | None = None,
    ) -> AsyncClient:
        http_client = client_factory(headers=headers, timeout=timeout, auth=auth)
        http_client.event_hooks["response"].append(record_rpc_response)
        return http_client

    @asynccontextmanager
    async def open_transport() -> AsyncIterator[TransportStreams]:
        async with open_sdk_transport() as (read, write):
            yield _StructuredContentStash(read), write

    @asynccontextmanager
    async def open_sdk_transport() -> AsyncIterator[TransportStreams]:
        if transport == MCPTransport.STREAMABLE_HTTP:
            async with (
                tracked_client_factory(headers=auth_headers, auth=auth) as http_client,
                streamable_http_client(
                    server_url,
                    http_client=http_client,
                    max_sse_event_size=MAX_SSE_EVENT_SIZE_BYTES,
                ) as streams,
            ):
                yield streams
            return
        # SSE. httpx2.Auth with requires_response_body=True (as in the MCP OAuth
        # provider) reads the whole response body, which never ends on SSE.
        # Avoid passing auth for SSE; rely on headers.
        async with sse_client(
            server_url,
            headers=auth_headers,
            httpx_client_factory=tracked_client_factory,
        ) as streams:
            yield streams

    def new_client(
        mode: ConnectMode, prior_discover: DiscoverResult | None = None
    ) -> Client:
        # Onyx caches tool listings in its database, so the SDK response cache
        # is off.
        return _FormElicitationClient(
            open_transport(),
            mode=mode,
            prior_discover=prior_discover,
            read_timeout_seconds=MCP_TOOL_CALL_TIMEOUT_SECONDS,
            client_info=ONYX_MCP_CLIENT_INFO,
            cache=None,
        )

    async def connect(stack: AsyncExitStack) -> Client:
        server_key = (transport, server_url)
        if server_key in _LEGACY_SERVERS:
            try:
                return await stack.enter_async_context(new_client("legacy"))
            except Exception as error:
                if not _handshake_rejected(error, last_rpc_response):
                    raise
                # The server changed its protocol version since the last
                # connection.
                _LEGACY_SERVERS.discard(server_key)
                last_rpc_response.clear()
        discovered = _DISCOVERED_SERVERS.get(server_key)
        if discovered is not None and discovered.expires_at > time.monotonic():
            # The server's public answer to server/discover still holds, so the
            # session adopts it with no round trip.
            return await stack.enter_async_context(
                new_client(discovered.version, discovered.result)
            )
        # mode="auto" sends server/discover (2026-07-28) and falls back to the
        # initialize handshake on older servers.
        mcp_client = await stack.enter_async_context(new_client("auto"))
        session = mcp_client.session
        if session.initialize_result is not None:
            _LEGACY_SERVERS.add(server_key)
        elif (
            (result := session.discover_result) is not None
            and session.protocol_version is not None
            and result.cache_scope == "public"
            and result.ttl_ms > 0
        ):
            if len(_DISCOVERED_SERVERS) >= _MAX_DISCOVERED_SERVERS:
                _DISCOVERED_SERVERS.clear()
            _DISCOVERED_SERVERS[server_key] = _DiscoveredServer(
                result=result,
                version=session.protocol_version,
                expires_at=time.monotonic() + result.ttl_ms / 1000,
            )
        return mcp_client

    async def run_client_function() -> T:
        try:
            async with AsyncExitStack() as stack:
                mcp_client = await connect(stack)
                return await function(mcp_client.session, **kwargs)
        except Exception as error:
            transport_error = _transport_error(error, last_rpc_response)
            if transport_error is None:
                raise
            raise transport_error from error

    return run_client_function


# A server that does not know server/discover can let the probe wait for the
# SDK's discover timeout (10 seconds) before the client falls back to
# initialize. Later connections to such a server go straight to initialize.
# Only the legacy verdict is kept: a 2026-07-28 connection needs the discover
# result for the server's capabilities and instructions.
_LEGACY_SERVERS: set[tuple[MCPTransport, str]] = set()


class _DiscoveredServer(BaseModel):
    """A 2026-07-28 server's public answer to server/discover, the version
    that the session chose from it, and when the answer expires
    (`time.monotonic()`)."""

    result: DiscoverResult
    version: str
    expires_at: float


# A 2026-07-28 server is probed once while its public discover answer lasts
# (its ttlMs). A private answer can differ by credential, so it is not kept.
_DISCOVERED_SERVERS: dict[tuple[MCPTransport, str], _DiscoveredServer] = {}
_MAX_DISCOVERED_SERVERS = 1024


def _handshake_rejected(
    error: BaseException, last_rpc_response: list[Response]
) -> bool:
    """Whether the server answered the handshake with a protocol error, not
    with an auth rejection, a rate limit or a timeout."""
    if not any(isinstance(item, MCPError) for item in _chained_errors(error)):
        return False
    transport_error = _transport_error(error, last_rpc_response)
    if transport_error is None:
        return True
    return isinstance(transport_error, HTTPStatusError) and (
        transport_error.response.status_code not in (401, 403, 429)
    )


# 4xx answers that a retry can pass: a timeout, a conflict, too early and
# a rate limit.
_PASSING_CLIENT_ERRORS = frozenset({408, 409, 425, 429})

# The SDK raises this for an HTTP error answer that has no JSON-RPC error body.
_HTTP_ERROR_STAND_IN = "Server returned an error response"


def _transport_error(
    error: BaseException, last_rpc_response: list[Response]
) -> Exception | None:
    """The transport failure behind an SDK MCPError: the HTTP error answer to
    the last JSON-RPC POST, or a timeout. A JSON-RPC error that the server
    sent with a 4xx answer stays, except for 401 and 403, which mean the
    server refused the credential, and a 4xx that a retry can pass, such as
    429. A 5xx answer always gives its status: the server failed, whatever
    its body says."""
    mcp_error = next(
        (item for item in _chained_errors(error) if isinstance(item, MCPError)), None
    )
    if mcp_error is None:
        return None
    response = last_rpc_response[0] if last_rpc_response else None
    if response is not None and (
        response.status_code in (401, 403)
        or response.status_code in _PASSING_CLIENT_ERRORS
        or response.status_code >= 500
        or (response.status_code >= 400 and mcp_error.message == _HTTP_ERROR_STAND_IN)
    ):
        return HTTPStatusError(
            f"MCP server answered HTTP {response.status_code}",
            request=response.request,
            response=response,
        )
    if mcp_error.code == REQUEST_TIMEOUT:
        return TimeoutError(mcp_error.message)
    return None


def is_insufficient_scope_response(response: Response) -> bool:
    """A 403 whose WWW-Authenticate challenge says ``insufficient_scope``:
    the token lacks a scope that only the user can grant."""
    return (
        response.status_code == 403
        and extract_field_from_www_auth(response, "error") == "insufficient_scope"
    )


def has_insufficient_scope_response(error: BaseException) -> bool:
    """Whether the server refused the call for a missing scope
    (``is_insufficient_scope_response``), as a call with no OAuth provider,
    such as over SSE, sees it."""
    return any(
        isinstance(current, HTTPStatusError)
        and is_insufficient_scope_response(current.response)
        for current in _chained_errors(error)
    )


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


# The SDK has no error type for this. It only sends the location in the message.
_UNFOLLOWED_REDIRECT = re.compile(r"^Redirect to (\S+) not followed;")


def unfollowed_redirect(error: BaseException) -> str | None:
    """The location of a cross-origin redirect that the SDK did not follow,
    if that is why the call failed. A redirect from HTTPS to HTTP is not one."""
    for current in _chained_errors(error):
        if isinstance(current, HTTPStatusError):
            location = redirect_location(current.response)
            if location is not None and not (
                current.request.url.scheme == "https" and location.scheme == "http"
            ):
                return str(location)
        if isinstance(current, MCPError) and current.code == INVALID_REQUEST:
            match = _UNFOLLOWED_REDIRECT.match(current.message)
            if match is not None:
                return match.group(1)
    return None


def is_unreachable_error(error: BaseException) -> bool:
    """Whether the server did not answer: no connection, or no answer in time."""
    return any(
        isinstance(current, (TransportError, TimeoutError))
        for current in _chained_errors(error)
    )


# A server's own text reaches the user, so it is cut to this length.
MAX_SERVER_MESSAGE_CHARS = 300

# The SDK writes these JSON-RPC errors itself when the server sent none: an
# HTTP error with no JSON-RPC body, a lost connection or an unreadable answer.
# A lost connection has the code -32000, which servers also use, so its
# message tells it apart.
_SDK_ERROR_CODES = frozenset({PARSE_ERROR, REQUEST_TIMEOUT})
_SDK_ERROR_MESSAGE = re.compile(
    rf"^(?:{re.escape(_HTTP_ERROR_STAND_IN)}$|Not Found$|Session terminated$"
    r"|Connection closed$"
    r"|Unexpected content type:|Redirect to |server answered a request with 202)"
)


def _is_server_rpc_error(error: BaseException) -> bool:
    """Whether the error is a JSON-RPC error that the server sent."""
    return (
        isinstance(error, MCPError)
        and error.code not in _SDK_ERROR_CODES
        and not _SDK_ERROR_MESSAGE.match(error.message)
    )


def _error_body_message(response: Response) -> str | None:
    """The message of a JSON error body that the client already read: a
    JSON-RPC error, an OAuth ``error_description``, or a plain
    ``message``."""
    try:
        body = response.json()
    # A deeply nested body exceeds the recursion limit of the JSON parser.
    except (StreamError, ValueError, RecursionError):
        return None
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    # A string "error" is an OAuth error code, not a reason.
    rpc_message = error.get("message") if isinstance(error, dict) else None
    return next(
        (
            value
            for value in (
                body.get("error_description"),
                rpc_message,
                body.get("message"),
            )
            if isinstance(value, str) and value.strip()
        ),
        None,
    )


def server_message(error: BaseException) -> str | None:
    """The reason that the server gave when it refused a request, as one
    line of plain text of at most MAX_SERVER_MESSAGE_CHARS: the
    ``error_description`` of its WWW-Authenticate challenge, the message of
    its JSON error body, or its JSON-RPC error. None when the server gave no
    reason, for example when it did not answer."""
    for current in _chained_errors(error):
        text: str | None = None
        if isinstance(current, HTTPStatusError):
            text = (
                extract_field_from_www_auth(current.response, "error_description") or ""
            ).strip() or _error_body_message(current.response)
        elif isinstance(current, MCPError) and _is_server_rpc_error(current):
            text = current.message
        line = plain_line(text or "")
        if line is not None:
            return line
    return None


def plain_line(text: str) -> str | None:
    """Untrusted text from a server as one line of at most
    MAX_SERVER_MESSAGE_CHARS. None when the text is blank."""
    line = " ".join(text.split())
    if not line:
        return None
    if len(line) <= MAX_SERVER_MESSAGE_CHARS:
        return line
    return line[: MAX_SERVER_MESSAGE_CHARS - 1].rstrip() + "…"


# JSON-RPC reserves these codes for the server's own errors, which are often
# passing, such as an overload or a lost session.
_SERVER_ERROR_CODES = range(-32099, -31999)


def is_server_refusal(error: BaseException) -> bool:
    """Whether the server answered and refused the request: an HTTP 4xx
    answer that a retry cannot pass, or a JSON-RPC error of its own that is
    not an internal or server error. No answer, a timeout, a 5xx or a rate
    limit can pass, so none of them is a refusal."""
    status = http_status(error)
    if status is not None:
        return 400 <= status < 500 and status not in _PASSING_CLIENT_ERRORS
    if is_unreachable_error(error):
        return False
    return any(
        isinstance(current, MCPError)
        and _is_server_rpc_error(current)
        and current.code != INTERNAL_ERROR
        and current.code not in _SERVER_ERROR_CODES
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


def _call_result_type(value: Any) -> str:
    if isinstance(value, InputRequiredResult) or (
        isinstance(value, dict) and value.get("resultType") == "input_required"
    ):
        return "input_required"
    return "complete"


# A tools/call answer: the result, or a form that needs the user's input
# (2026-07-28).
_CALL_RESULT: TypeAdapter[MCPCallResult | InputRequiredResult] = TypeAdapter(
    Annotated[
        Annotated[MCPCallResult, Tag("complete")]
        | Annotated[InputRequiredResult, Tag("input_required")],
        Discriminator(_call_result_type),
    ]
)


def _call_mcp_tool(
    tool_name: str,
    arguments: dict[str, Any],
    meta: dict[str, JsonValue] | None = None,
    input_responses: InputResponses | None = None,
    request_state: str | None = None,
) -> MCPClientFunction[MCPCallResult | InputRequiredResult]:
    async def call_tool(session: ClientSession) -> MCPCallResult | InputRequiredResult:
        # Not `session.call_tool`: its output check fetches tools/list for a
        # tool that this session did not list (python-sdk#3513).
        request = CallToolRequest(
            params=CallToolRequestParams(
                name=tool_name,
                arguments=arguments,
                input_responses=input_responses,
                request_state=request_state,
                meta=None if meta is None else cast(RequestParamsMeta, meta),
            )
        )
        try:
            return await session.send_request(request, _CALL_RESULT)
        except MCPError as error:
            if error.code != HEADER_MISMATCH:
                raise
            # A 2026-07-28 tool can mirror arguments in Mcp-Param-* headers.
            # The session learns them from tools/list, as the SDK Client does.
            await _list_all_tools(session)
            return await session.send_request(request, _CALL_RESULT)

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
    input_responses: InputResponses | None = None,
    request_state: str | None = None,
) -> MCPCallResult | InputRequiredResult:
    """Call a tool until it completes, needs the user's input, or the caller
    cancels the request. `meta` is the request's MCP _meta. A call that
    gives the user's input to a form sends the form's `request_state`
    back with `input_responses`."""
    return _call_mcp_client_function_sync(
        _call_mcp_tool(tool_name, arguments, meta, input_responses, request_state),
        server_url,
        connection_headers,
        transport,
        auth,
        cancellation=cancellation,
    )


async def _connected(_session: ClientSession) -> None:
    """Nothing: the runner already negotiated the protocol version."""


async def connect_mcp_client(
    server_url: str,
    connection_headers: dict[str, str] | None = None,
    transport: MCPTransport = MCPTransport.STREAMABLE_HTTP,
    auth: OAuthClientProvider | None = None,
    httpx_client_factory: McpHttpClientFactory | None = None,
) -> None:
    """Open a connection and negotiate a protocol version, then close it."""
    await call_mcp_client_function_async(
        _connected,
        server_url,
        connection_headers,
        transport,
        auth,
        httpx_client_factory=httpx_client_factory,
    )


# Code mode shows the first line, so a longer text is cut here, before it is
# stored.
MAX_SERVER_INSTRUCTIONS_CHARS = 4_000
# A server's own name starts the model names of its tools, which stop at 64
# characters.
MAX_SERVER_NAME_CHARS = 48


# A server that pages its tool list longer than this is broken or hostile.
MAX_TOOL_LIST_PAGES = 100
# A member can add any server URL, and the page and event limits alone let one
# listing read gigabytes. A listing of thousands of tools is a few MB.
MAX_TOOL_LIST_BYTES = 16 * 1024 * 1024
# Each page has its own read timeout; this bounds the whole list.
MAX_TOOL_LIST_SECONDS = 300


class MCPToolListIncomplete(Exception):
    """The server's tool list could not be read to its end."""


async def _list_all_tools(session: ClientSession) -> list[ListToolsResult]:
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


async def _list_pages(session: ClientSession) -> list[ListToolsResult]:
    pages: list[ListToolsResult] = []
    cursor: str | None = None
    seen_cursors: set[str] = set()
    for _ in range(MAX_TOOL_LIST_PAGES):
        page = await session.list_tools(
            params=PaginatedRequestParams(cursor=cursor) if cursor is not None else None
        )
        pages.append(page)
        # Only an absent cursor ends the list: a cursor is opaque, and "" is
        # one.
        cursor = page.next_cursor
        if cursor is None:
            return pages
        if cursor in seen_cursors:
            raise MCPToolListIncomplete(
                f"The server repeated the tool list cursor {cursor!r}."
            )
        seen_cursors.add(cursor)
    raise MCPToolListIncomplete(
        f"The server's tool list has more than {MAX_TOOL_LIST_PAGES} pages."
    )


async def _discover_mcp_tools(session: ClientSession) -> MCPToolListing:
    logger.info(
        "Connected to MCP server %s with protocol %s",
        session.server_info,
        session.protocol_version,
    )
    pages = await _list_all_tools(session)
    instructions = (session.instructions or "").strip()
    info = session.server_info
    return MCPToolListing(
        tools=[tool for page in pages for tool in page.tools],
        instructions=instructions[:MAX_SERVER_INSTRUCTIONS_CHARS] or None,
        refresh_ttl_seconds=_listing_ttl_seconds(pages),
        server_name=(
            (info.title or info.name).strip()[:MAX_SERVER_NAME_CHARS] or None
            if info
            else None
        ),
    )


def _listing_ttl_seconds(pages: list[ListToolsResult]) -> int | None:
    """The shortest public hint of the pages: each page has its own, and the
    listing is fresh only while every page is. None if a page has none."""
    ttls = [_public_ttl_seconds(page) for page in pages]
    if not ttls or any(ttl is None for ttl in ttls):
        return None
    return min(ttl for ttl in ttls if ttl is not None)


def _public_ttl_seconds(result: ListToolsResult) -> int | None:
    """How long the server says the listing stays fresh for every caller
    (2026-07-28 ``ttlMs`` with ``cacheScope: public``). None when the server
    gave no hint or a private one."""
    if "ttl_ms" not in result.model_fields_set or result.cache_scope != "public":
        return None
    return result.ttl_ms // 1000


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
    budget = ResponseBudget(MAX_TOOL_LIST_BYTES)

    def bounded_client_factory(
        headers: dict[str, str] | None = None,
        timeout: Timeout | None = None,
        auth: Auth | None = None,
    ) -> AsyncClient:
        return budget.attach(
            mcp_ssrf_httpx_client_factory(headers=headers, timeout=timeout, auth=auth)
        )

    try:
        return _call_mcp_client_function_sync(
            _discover_mcp_tools,
            server_url,
            connection_headers,
            transport,
            auth,
            httpx_client_factory=bounded_client_factory,
        )
    except Exception as error:
        count_failure(_discovery_failure(error))
        # The SDK can log a failed read and report a different error, so the
        # budget itself tells whether the limit stopped the listing.
        if budget.read > budget.max_bytes:
            raise MCPToolListIncomplete(
                "The server's tool list is larger than "
                f"{MAX_TOOL_LIST_BYTES // (1024 * 1024)} MB."
            ) from error
        if has_unauthorized_response(error):
            raise OnyxError(
                OnyxErrorCode.UNAUTHENTICATED,
                "MCP authentication failed (401 Unauthorized). Check your authentication settings and try again.",
            ) from error
        raise
