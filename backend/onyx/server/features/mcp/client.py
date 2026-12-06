"""
MCP (Model Context Protocol) Client Implementation

This module provides a proper MCP client that follows the JSON-RPC 2.0 specification
and handles connection initialization, session management, and protocol communication.
"""

from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterator
from contextlib import AsyncExitStack, asynccontextmanager
from enum import Enum
from types import TracebackType
from typing import Annotated, Any, Dict, Literal, Self, TypeVar

import anyio
from httpx2 import (
    AsyncClient,
    Auth,
    HTTPStatusError,
    Response,
    Timeout,
    TransportError,
)
from mcp import Client, ClientSession
from mcp.client._transport import ReadStream, TransportStreams
from mcp.client.auth import OAuthClientProvider
from mcp.client.session import ClientRequestContext
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import McpHttpClientFactory
from mcp.shared.exceptions import MCPError
from mcp.shared.message import SessionMessage
from mcp.types import (
    HEADER_MISMATCH,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    REQUEST_TIMEOUT,
    CallToolRequest,
    CallToolRequestParams,
    ClientCapabilities,
    Completion,
    ElicitRequest,
    ElicitRequestParams,
    ElicitResult,
    ErrorData,
    GetPromptResult,
    Implementation,
    InputRequiredResult,
    InputResponses,
    JSONRPCResponse,
    ListToolsResult,
    PaginatedRequestParams,
    PaginatedResult,
    Prompt,
    PromptReference,
    ReadResourceResult,
    Resource,
    ResourceTemplate,
    ResourceTemplateReference,
    ServerCapabilities,
)
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import BaseModel, Discriminator, Tag, TypeAdapter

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
    MCPCallProgress,
    MCPCallResult,
    MCPContextListing,
    MCPElicitation,
    MCPInputRequired,
    MCPToolListing,
)
from onyx.server.features.mcp.ssrf import mcp_ssrf_httpx_client_factory
from onyx.utils.fleet_telemetry import MCPFailure, count_failure, error_category
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import (
    run_async_sync_no_cancel,
    run_until_cancelled,
)
from onyx.utils.url import SSRFException

logger = setup_logger()

T = TypeVar("T", covariant=True)

MCPClientFunction = Callable[[ClientSession], Coroutine[Any, Any, T]]

ONYX_MCP_CLIENT_INFO = Implementation(name="onyx", version=__version__)

# A call retries a server that answers only with request state (2026-07-28
# InputRequiredResult with no input requests) this many times, after a wait
# that doubles from the first value to the cap. The values match the MCP
# SDK's own input-required driver.
MAX_STATE_ONLY_RETRIES = 10
STATE_ONLY_BACKOFF_INITIAL_SECONDS = 0.05
STATE_ONLY_BACKOFF_CAP_SECONDS = 0.25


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


async def _no_pushed_elicitation(
    context: ClientRequestContext,  # noqa: ARG001
    params: ElicitRequestParams,  # noqa: ARG001
) -> ElicitResult | ErrorData:
    # Only a handshake-era server pushes elicitation/create, and the session
    # does not offer elicitation to one.
    return ErrorData(code=INVALID_REQUEST, message="Elicitation not supported")


class _ElicitingSession(ClientSession):
    """Offers form and URL elicitation only on 2026-07-28, where a server asks
    for input in a tools/call result and the call continues in a later
    request. A handshake-era server asks over the open connection, which a
    chat that waits for the user does not keep."""

    def _build_capabilities(self, version: str) -> ClientCapabilities:
        capabilities = super()._build_capabilities(version)
        if version in MODERN_PROTOCOL_VERSIONS:
            return capabilities
        return capabilities.model_copy(update={"elicitation": None})


class _OnyxClient(Client):
    """The SDK client, with a session that offers elicitation only where Onyx
    can answer it (`_ElicitingSession`)."""

    async def _build_session(self, exit_stack: AsyncExitStack) -> ClientSession:
        session = await super()._build_session(exit_stack)
        if self.elicitation_callback is None:
            return session
        # The SDK builds a plain ClientSession; this one has its state and
        # changes only the capabilities that it advertises.
        session.__class__ = _ElicitingSession
        return session


def _create_mcp_client_function_runner(
    function: Callable[[ClientSession], Coroutine[Any, Any, T]],
    server_url: str,
    connection_headers: dict[str, str] | None = None,
    transport: MCPTransport = MCPTransport.STREAMABLE_HTTP,
    auth: OAuthClientProvider | None = None,
    httpx_client_factory: McpHttpClientFactory | None = None,
    offer_elicitation: bool = False,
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
                streamable_http_client(server_url, http_client=http_client) as streams,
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

    async def run_client_function() -> T:
        try:
            # mode="auto" sends server/discover (2026-07-28) and falls back to
            # the initialize handshake on older servers. Onyx caches tool
            # listings in its database, so the SDK response cache is off.
            async with _OnyxClient(
                open_transport(),
                mode="auto",
                read_timeout_seconds=MCP_TOOL_CALL_TIMEOUT_SECONDS,
                client_info=ONYX_MCP_CLIENT_INFO,
                cache=None,
                elicitation_callback=_no_pushed_elicitation
                if offer_elicitation
                else None,
            ) as mcp_client:
                return await function(mcp_client.session, **kwargs)
        except Exception as error:
            transport_error = _transport_error(error, last_rpc_response)
            if transport_error is None:
                raise
            raise transport_error from error

    return run_client_function


# The SDK raises this for an HTTP error answer that has no JSON-RPC error body.
_HTTP_ERROR_STAND_IN = "Server returned an error response"


def _transport_error(
    error: BaseException, last_rpc_response: list[Response]
) -> Exception | None:
    """The transport failure behind an SDK MCPError: the HTTP error answer to
    the last JSON-RPC POST, or a timeout. A JSON-RPC error that the server
    sent with a 4xx answer stays, except for 401 and 403, which mean the
    server refused the credential, and 429, which asks the client to wait."""
    mcp_error = next(
        (item for item in _chained_errors(error) if isinstance(item, MCPError)), None
    )
    if mcp_error is None:
        return None
    response = last_rpc_response[0] if last_rpc_response else None
    if response is not None and (
        response.status_code in (401, 403, 429)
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


def ssrf_block(error: BaseException) -> SSRFException | None:
    """The block of Onyx's own SSRF guard in the error's chain, if any."""
    return next(
        (
            current
            for current in _chained_errors(error)
            if isinstance(current, SSRFException)
        ),
        None,
    )


def jsonrpc_error(error: BaseException) -> MCPError | None:
    """The JSON-RPC error that the server answered with, if any."""
    return next(
        (
            current
            for current in _chained_errors(error)
            if isinstance(current, MCPError)
        ),
        None,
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
    offer_elicitation: bool = False,
    **kwargs: Any,
) -> T:
    run_client_function = _create_mcp_client_function_runner(
        function,
        server_url,
        connection_headers,
        transport,
        auth,
        offer_elicitation=offer_elicitation,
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


def _tool_call_kind(value: Any) -> Literal["input", "result"]:
    """An InputRequiredResult says so in resultType; any other answer,
    including one from a server before 2026-07-28, is the call's result."""
    return (
        "input"
        if isinstance(value, dict) and value.get("resultType") == "input_required"
        else "result"
    )


_TOOL_CALL_ANSWER: TypeAdapter[MCPCallResult | InputRequiredResult] = TypeAdapter(
    Annotated[
        Annotated[MCPCallResult, Tag("result")]
        | Annotated[InputRequiredResult, Tag("input")],
        Discriminator(_tool_call_kind),
    ]
)


def _input_required(
    result: InputRequiredResult, offer_elicitation: bool
) -> MCPInputRequired:
    """The elicitations that a call waits for. Onyx offers no sampling and no
    roots, so a server that asks for them, or for an elicitation it was not
    offered, fails the call."""
    elicitations: dict[str, MCPElicitation] = {}
    for key, request in (result.input_requests or {}).items():
        if not offer_elicitation or not isinstance(request, ElicitRequest):
            raise RuntimeError(
                f"The MCP server asked for {request.method}, which Onyx did not offer"
            )
        elicitations[key] = MCPElicitation.from_params(request.params)
    return MCPInputRequired(
        elicitations=elicitations, request_state=result.request_state
    )


def _call_mcp_tool(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    offer_elicitation: bool,
    input_responses: dict[str, ElicitResult] | None,
    request_state: str | None,
    on_progress: Callable[[MCPCallProgress], None] | None,
) -> MCPClientFunction[MCPCallResult | MCPInputRequired]:
    async def progress(
        progress: float, total: float | None, message: str | None
    ) -> None:
        if on_progress is not None:
            on_progress(
                MCPCallProgress(progress=progress, total=total, message=message)
            )

    async def send(
        session: ClientSession, request: CallToolRequest
    ) -> MCPCallResult | InputRequiredResult:
        return await session.send_request(
            request,
            _TOOL_CALL_ANSWER,
            progress_callback=progress if on_progress is not None else None,
        )

    async def call(
        session: ClientSession,
        responses: dict[str, ElicitResult] | None,
        state: str | None,
    ) -> MCPCallResult | InputRequiredResult:
        # Not `session.call_tool`: its output check fetches tools/list for a
        # tool that this session did not list (python-sdk#3513), and Onyx
        # checks the saved output schema itself.
        sent: InputResponses | None = dict(responses) if responses is not None else None
        request = CallToolRequest(
            params=CallToolRequestParams(
                name=tool_name,
                arguments=arguments,
                input_responses=sent,
                request_state=state,
            )
        )
        try:
            return await send(session, request)
        except MCPError as error:
            if error.code != HEADER_MISMATCH:
                raise
            # A 2026-07-28 tool can mirror arguments in Mcp-Param-* headers.
            # The session learns them from tools/list, as the SDK Client does.
            await _list_all_tools(session)
            return await send(session, request)

    async def call_tool(session: ClientSession) -> MCPCallResult | MCPInputRequired:
        # One deadline bounds the call with its retries, not each request.
        try:
            with anyio.fail_after(MCP_TOOL_CALL_TIMEOUT_SECONDS):
                return await call_until_done(session)
        except TimeoutError as error:
            raise TimeoutError(
                "The MCP tool call took longer than "
                f"{MCP_TOOL_CALL_TIMEOUT_SECONDS} seconds"
            ) from error

    async def call_until_done(
        session: ClientSession,
    ) -> MCPCallResult | MCPInputRequired:
        responses, state = input_responses, request_state
        # A server that answers only with request state is asked again after
        # a wait that doubles to a cap, as the SDK's own driver does.
        delay = STATE_ONLY_BACKOFF_INITIAL_SECONDS
        for attempt in range(MAX_STATE_ONLY_RETRIES + 1):
            result = await call(session, responses, state)
            if isinstance(result, MCPCallResult):
                return result
            if result.input_requests:
                return _input_required(result, offer_elicitation)
            # Only request state: the server is not done yet.
            if attempt == MAX_STATE_ONLY_RETRIES:
                break
            await anyio.sleep(delay)
            delay = min(delay * 2, STATE_ONLY_BACKOFF_CAP_SECONDS)
            responses, state = None, result.request_state
        raise RuntimeError(
            "The MCP server asked to retry the call more than "
            f"{MAX_STATE_ONLY_RETRIES} times"
        )

    return call_tool


def call_mcp_tool(
    server_url: str,
    tool_name: str,
    arguments: dict[str, Any],
    connection_headers: dict[str, str] | None = None,
    transport: MCPTransport = MCPTransport.STREAMABLE_HTTP,
    auth: OAuthClientProvider | None = None,
    cancellation: CancellationSignal | None = None,
    *,
    offer_elicitation: bool = False,
    input_responses: dict[str, ElicitResult] | None = None,
    request_state: str | None = None,
    on_progress: Callable[[MCPCallProgress], None] | None = None,
) -> MCPCallResult | MCPInputRequired:
    """Call a tool until it completes, the server asks the user for input,
    or the caller cancels the request. `offer_elicitation` offers elicitation
    to a 2026-07-28 server; the call then can return the input that the
    server needs. `input_responses` and `request_state` continue such a call.
    `on_progress` gets the server's progress notifications while the call
    runs."""
    return _call_mcp_client_function_sync(
        _call_mcp_tool(
            tool_name,
            arguments,
            offer_elicitation=offer_elicitation,
            input_responses=input_responses,
            request_state=request_state,
            on_progress=on_progress,
        ),
        server_url,
        connection_headers,
        transport,
        auth,
        cancellation=cancellation,
        offer_elicitation=offer_elicitation,
    )


async def _connected(_session: ClientSession) -> None:
    """Nothing: the runner already negotiated the protocol version."""


async def connect_mcp_client(
    server_url: str,
    connection_headers: dict[str, str] | None = None,
    transport: MCPTransport = MCPTransport.STREAMABLE_HTTP,
    auth: OAuthClientProvider | None = None,
) -> None:
    """Open a connection and negotiate a protocol version, then close it."""
    await call_mcp_client_function_async(
        _connected,
        server_url,
        connection_headers,
        transport,
        auth,
    )


# Code mode shows the first line, so a longer text is cut here, before it is
# stored.
MAX_SERVER_INSTRUCTIONS_CHARS = 4_000


# A server that pages a list longer than this is broken or hostile.
MAX_LIST_PAGES = 100
# Each page has its own read timeout; this bounds the whole list.
MAX_LIST_SECONDS = 300


class MCPListIncomplete(Exception):
    """The server's list could not be read to its end."""


async def _all_pages[P: PaginatedResult](
    fetch: Callable[[PaginatedRequestParams | None], Awaitable[P]], kind: str
) -> list[P]:
    """Every page of a paginated list, within MAX_LIST_SECONDS. Raises
    instead of returning a partial list, because a sync deletes the saved
    tools that the list leaves out."""
    try:
        with anyio.fail_after(MAX_LIST_SECONDS):
            return await _pages(fetch, kind)
    except TimeoutError as error:
        raise MCPListIncomplete(
            f"The server's {kind} list took longer than {MAX_LIST_SECONDS} seconds."
        ) from error


async def _pages[P: PaginatedResult](
    fetch: Callable[[PaginatedRequestParams | None], Awaitable[P]], kind: str
) -> list[P]:
    pages: list[P] = []
    cursor: str | None = None
    seen_cursors: set[str] = set()
    for _ in range(MAX_LIST_PAGES):
        page = await fetch(
            PaginatedRequestParams(cursor=cursor) if cursor is not None else None
        )
        pages.append(page)
        # Only an absent cursor ends the list: a cursor is opaque, and "" is
        # one.
        cursor = page.next_cursor
        if cursor is None:
            return pages
        if cursor in seen_cursors:
            raise MCPListIncomplete(
                f"The server repeated the {kind} list cursor {cursor!r}."
            )
        seen_cursors.add(cursor)
    raise MCPListIncomplete(
        f"The server's {kind} list has more than {MAX_LIST_PAGES} pages."
    )


async def _list_all_tools(session: ClientSession) -> list[ListToolsResult]:
    return await _all_pages(lambda params: session.list_tools(params=params), "tool")


async def _discover_mcp_tools(session: ClientSession) -> MCPToolListing:
    logger.info(
        "Connected to MCP server %s with protocol %s",
        session.server_info,
        session.protocol_version,
    )
    pages = await _list_all_tools(session)
    instructions = (session.instructions or "").strip()
    return MCPToolListing(
        tools=[tool for page in pages for tool in page.tools],
        instructions=instructions[:MAX_SERVER_INSTRUCTIONS_CHARS] or None,
        refresh_ttl_seconds=_listing_ttl_seconds(pages),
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
    # A list deadline raises MCPListIncomplete from a TimeoutError.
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


async def _optional_pages[P: PaginatedResult](
    fetch: Callable[[PaginatedRequestParams | None], Awaitable[P]], kind: str
) -> list[P]:
    """``_all_pages``, or none when the server does not have the method."""
    try:
        return await _all_pages(fetch, kind)
    except MCPError as error:
        if error.code != METHOD_NOT_FOUND:
            raise
        return []


async def _list_mcp_context(session: ClientSession) -> MCPContextListing:
    """The resources, resource templates and prompts that the server
    advertises, each list read to its last page."""
    capabilities = session.server_capabilities or ServerCapabilities()
    resources: list[Resource] = []
    templates: list[ResourceTemplate] = []
    prompts: list[Prompt] = []
    if capabilities.resources is not None:
        for page in await _optional_pages(
            lambda params: session.list_resources(params=params), "resource"
        ):
            resources += page.resources
        for template_page in await _optional_pages(
            lambda params: session.list_resource_templates(params=params),
            "resource template",
        ):
            templates += template_page.resource_templates
    if capabilities.prompts is not None:
        for prompt_page in await _optional_pages(
            lambda params: session.list_prompts(params=params), "prompt"
        ):
            prompts += prompt_page.prompts
    return MCPContextListing(
        resources=resources,
        resource_templates=templates,
        prompts=prompts,
        completions=capabilities.completions is not None,
        protocol_version=session.protocol_version,
    )


def list_mcp_context(
    server_url: str,
    connection_headers: dict[str, str] | None = None,
    transport: MCPTransport = MCPTransport.STREAMABLE_HTTP,
    auth: OAuthClientProvider | None = None,
) -> MCPContextListing:
    return _call_mcp_client_function_sync(
        _list_mcp_context, server_url, connection_headers, transport, auth
    )


def read_mcp_resource(
    uri: str,
    server_url: str,
    connection_headers: dict[str, str] | None = None,
    transport: MCPTransport = MCPTransport.STREAMABLE_HTTP,
    auth: OAuthClientProvider | None = None,
) -> ReadResourceResult:
    """Read a resource by URI. The URI need not be in ``resources/list``: a
    tool can link to a resource that the server does not list."""

    async def read(session: ClientSession) -> ReadResourceResult:
        return await session.read_resource(uri)

    return _call_mcp_client_function_sync(
        read, server_url, connection_headers, transport, auth
    )


def get_mcp_prompt(
    name: str,
    arguments: dict[str, str],
    server_url: str,
    connection_headers: dict[str, str] | None = None,
    transport: MCPTransport = MCPTransport.STREAMABLE_HTTP,
    auth: OAuthClientProvider | None = None,
) -> GetPromptResult:
    async def get(session: ClientSession) -> GetPromptResult:
        return await session.get_prompt(name, arguments)

    return _call_mcp_client_function_sync(
        get, server_url, connection_headers, transport, auth
    )


def complete_mcp_argument(
    ref: ResourceTemplateReference | PromptReference,
    argument: dict[str, str],
    context_arguments: dict[str, str],
    server_url: str,
    connection_headers: dict[str, str] | None = None,
    transport: MCPTransport = MCPTransport.STREAMABLE_HTTP,
    auth: OAuthClientProvider | None = None,
) -> Completion:
    """The server's suggestions for one argument of a prompt or a resource
    template. ``argument`` holds its name and the text typed so far."""

    async def complete(session: ClientSession) -> Completion:
        result = await session.complete(ref, argument, context_arguments or None)
        return result.completion

    return _call_mcp_client_function_sync(
        complete, server_url, connection_headers, transport, auth
    )
