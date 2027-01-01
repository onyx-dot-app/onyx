import asyncio
import json
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from contextlib import suppress
from typing import Literal, TypedDict

import httpx2
from mcp import ClientSession
from mcp.client.auth.utils import extract_resource_metadata_from_www_auth

from onyx.db.enums import MCPTransport
from onyx.server.features.mcp.client import (
    MAX_TOOL_LIST_BYTES,
    MAX_TOOL_LIST_SECONDS,
    _list_all_tools,
    call_mcp_client_function_async,
)
from onyx.server.features.mcp.models import (
    MCPOAuthProbeResult,
    MCPPublicProbeResult,
    MCPSetupProbeResult,
    MCPUnknownAuthProbeResult,
    MCPUnreachableProbeResult,
)
from onyx.server.features.mcp.oauth_discovery import discover_oauth_capabilities
from onyx.server.features.mcp.ssrf import ResponseBudget, mcp_ssrf_httpx_client_factory
from onyx.utils.fleet_telemetry import MCPFailure, count_failure
from onyx.utils.url import SSRFException

_CONNECT_TIMEOUT_SECONDS = 5
_LIST_PAGE_TIMEOUT_SECONDS = 10
_PROBE_TIMEOUT_SECONDS = 2 * (_CONNECT_TIMEOUT_SECONDS + MAX_TOOL_LIST_SECONDS) + 15


class MCPProbeProgress(TypedDict):
    type: Literal["progress"]
    stage: Literal["contacting_server", "authentication"]
    state: Literal["pending", "success", "error"]


class MCPProbeCompletion(TypedDict):
    type: Literal["result"]
    result: dict[str, object]


Progress = Callable[[MCPProbeProgress], Awaitable[None]]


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
        async with asyncio.timeout(_PROBE_TIMEOUT_SECONDS):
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
    # The responses of one transport attempt share the limit.
    budget = ResponseBudget(MAX_TOOL_LIST_BYTES)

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
        client = budget.attach(
            mcp_ssrf_httpx_client_factory(headers=headers, timeout=timeout, auth=auth)
        )
        client.event_hooks["response"].append(record_challenge)
        return client

    try:

        def reset_page_deadline() -> None:
            deadline.reschedule(
                asyncio.get_running_loop().time() + _LIST_PAGE_TIMEOUT_SECONDS
            )

        async def inspect(session: ClientSession) -> tuple[str, int]:
            reset_page_deadline()
            await contacted()
            pages = await _list_all_tools(session, on_page=reset_page_deadline)
            # A 2026-07-28 server may leave out its name.
            server_info = session.server_info
            return (
                server_info.name if server_info else "",
                sum(len(page.tools) for page in pages),
            )

        async with asyncio.timeout(_CONNECT_TIMEOUT_SECONDS) as deadline:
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
            discovery, resource_name = await discover_oauth_capabilities(
                server_url,
                challenge_url=extract_resource_metadata_from_www_auth(challenge),
            )
            if discovery.status == "metadata_found":
                return MCPOAuthProbeResult(
                    discovery=discovery,
                    transport=MCPTransport.SSE if sse_established else None,
                    resource_name=resource_name,
                )
            return MCPUnknownAuthProbeResult(
                transport=MCPTransport.SSE if sse_established else None,
                resource_name=resource_name,
            )
    return None
