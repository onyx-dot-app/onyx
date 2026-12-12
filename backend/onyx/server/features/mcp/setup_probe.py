import asyncio
import json
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Iterator,
)
from contextlib import suppress
from typing import Literal, TypedDict

import httpx2
from mcp import ClientSession
from mcp.client.auth.utils import extract_resource_metadata_from_www_auth

from onyx.db.enums import MCPTransport
from onyx.server.features.mcp.client import call_mcp_client_function_async
from onyx.server.features.mcp.models import (
    MCPOAuthProbeResult,
    MCPPublicProbeResult,
    MCPSetupProbeResult,
    MCPUnknownAuthProbeResult,
    MCPUnreachableProbeResult,
)
from onyx.server.features.mcp.oauth_discovery import discover_oauth_capabilities
from onyx.server.features.mcp.ssrf import mcp_ssrf_httpx_client_factory
from onyx.utils.fleet_telemetry import MCPFailure, count_failure
from onyx.utils.url import SSRFException


class MCPProbeProgress(TypedDict):
    type: Literal["progress"]
    stage: Literal["contacting_server", "authentication"]
    state: Literal["pending", "success", "error"]


class MCPProbeCompletion(TypedDict):
    type: Literal["result"]
    result: dict[str, object]


Progress = Callable[[MCPProbeProgress], Awaitable[None]]

# Any user with create:integrations can probe a URL, so the server must not
# read an unbounded body into memory for them.
_MAX_PROBE_BYTES = 5 * 1024 * 1024


class ProbeResponseTooLarge(Exception):
    pass


class _BoundedStream(httpx2.AsyncByteStream):
    """The responses of one transport attempt share the limit."""

    def __init__(self, stream: httpx2.AsyncByteStream, read: list[int]) -> None:
        self._stream = stream
        self._read = read

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._stream:
            self._read[0] += len(chunk)
            if self._read[0] > _MAX_PROBE_BYTES:
                raise ProbeResponseTooLarge
            yield chunk

    async def aclose(self) -> None:
        await self._stream.aclose()


async def stream_mcp_probe(server_url: str) -> AsyncGenerator[str, None]:
    queue: asyncio.Queue[MCPProbeProgress | MCPProbeCompletion] = asyncio.Queue()

    async def run() -> None:
        try:
            result = await probe_mcp_server(server_url, queue.put)
            result_data = result.model_dump(mode="json")
        except Exception:
            result_data = MCPUnreachableProbeResult().model_dump(mode="json")
        await queue.put({"type": "result", "result": result_data})

    task = asyncio.create_task(run())
    try:
        while True:
            event = await queue.get()
            yield json.dumps(event) + "\n"
            if event["type"] == "result":
                break
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


def _leaf_errors(error: Exception) -> Iterator[Exception]:
    if isinstance(error, ExceptionGroup):
        for child in error.exceptions:
            yield from _leaf_errors(child)
    else:
        yield error


async def probe_mcp_server(
    server_url: str, progress: Progress | None = None
) -> MCPSetupProbeResult:
    contacted = False

    async def report_contact() -> None:
        nonlocal contacted
        if not contacted:
            contacted = True
            if progress:
                await progress(
                    {
                        "type": "progress",
                        "stage": "contacting_server",
                        "state": "success",
                    }
                )
                await progress(
                    {"type": "progress", "stage": "authentication", "state": "pending"}
                )

    if progress:
        await progress(
            {"type": "progress", "stage": "contacting_server", "state": "pending"}
        )
    result: MCPSetupProbeResult = MCPUnreachableProbeResult()
    try:
        async with asyncio.timeout(25):
            for transport in (MCPTransport.STREAMABLE_HTTP, MCPTransport.SSE):
                transport_result = await _probe_transport(
                    server_url, transport, report_contact
                )
                if transport_result is not None:
                    result = transport_result
                    break
    except Exception:
        result = MCPUnreachableProbeResult()
    if isinstance(result, MCPUnreachableProbeResult):
        count_failure(
            MCPFailure.PROBE_BLOCKED
            if result.reason == "blocked"
            else MCPFailure.PROBE_UNREACHABLE
        )
    if progress:
        await progress(
            {
                "type": "progress",
                "stage": "authentication" if contacted else "contacting_server",
                "state": "success" if result.kind in ("public", "oauth") else "error",
            }
        )
    return result


async def _probe_transport(
    server_url: str,
    transport: Literal[MCPTransport.STREAMABLE_HTTP, MCPTransport.SSE],
    contacted: Callable[[], Awaitable[None]],
) -> MCPSetupProbeResult | None:
    challenges: list[httpx2.Response] = []
    sse_established = False
    read = [0]

    async def bound_body(response: httpx2.Response) -> None:
        if isinstance(response.stream, httpx2.AsyncByteStream):
            response.stream = _BoundedStream(response.stream, read)

    async def record_challenge(response: httpx2.Response) -> None:
        # The SSE SDK logs message-POST errors instead of propagating them.
        nonlocal sse_established
        if (
            transport == MCPTransport.SSE
            and response.request.method == "GET"
            and response.is_success
            and response.headers.get("content-type", "").startswith("text/event-stream")
        ):
            sse_established = True
        if response.status_code in (401, 403):
            challenges.append(response)
            await contacted()

    def probe_client_factory(
        headers: dict[str, str] | None = None,
        timeout: httpx2.Timeout | None = None,
        auth: httpx2.Auth | None = None,
    ) -> httpx2.AsyncClient:
        client = mcp_ssrf_httpx_client_factory(
            headers=headers, timeout=timeout, auth=auth
        )
        client.event_hooks["response"].extend([bound_body, record_challenge])
        return client

    try:

        async def inspect(session: ClientSession) -> tuple[str, int]:
            await contacted()
            tools = await session.list_tools()
            # A 2026-07-28 server may leave out its name.
            server_info = session.server_info
            return server_info.name if server_info else "", len(tools.tools)

        async with asyncio.timeout(5):
            name, tool_count = await call_mcp_client_function_async(
                inspect,
                server_url,
                transport=transport,
                httpx_client_factory=probe_client_factory,
            )
        await contacted()
        return MCPPublicProbeResult(
            transport=transport, server_name=name, tool_count=tool_count
        )
    except Exception as error:
        errors = list(_leaf_errors(error))
        if any(isinstance(item, SSRFException) for item in errors):
            return MCPUnreachableProbeResult(reason="blocked")
        challenge = (
            challenges[0]
            if challenges
            else next(
                (
                    item.response
                    for item in errors
                    if isinstance(item, httpx2.HTTPStatusError)
                    and item.response.status_code in (401, 403)
                ),
                None,
            )
        )
        if challenge is not None:
            await contacted()
            discovery = await discover_oauth_capabilities(
                server_url,
                challenge_url=extract_resource_metadata_from_www_auth(challenge),
            )
            if discovery.status == "metadata_found":
                return MCPOAuthProbeResult(
                    discovery=discovery,
                    transport=MCPTransport.SSE if sse_established else None,
                )
            return MCPUnknownAuthProbeResult(
                transport=MCPTransport.SSE if sse_established else None
            )
    return None
