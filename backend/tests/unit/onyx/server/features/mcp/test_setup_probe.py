import asyncio
import gzip
import json
from collections.abc import AsyncIterator

import httpx2
import pytest

from onyx.db.enums import MCPTransport
from onyx.server.features.mcp import oauth_discovery, setup_probe
from onyx.server.features.mcp.ssrf import ResponseBudget, ResponseTooLarge
from onyx.utils.url import SSRFException


def _rpc_result(payload: dict) -> dict:
    if payload["method"] == "initialize":
        return {
            "protocolVersion": "2025-03-26",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "Support tools", "version": "1"},
        }
    assert payload["method"] == "tools/list"
    return {"tools": [{"name": "lookup_ticket", "inputSchema": {"type": "object"}}]}


def _rpc_reply(payload: dict) -> dict:
    """The answer of a 2025 server, which does not know server/discover."""
    if payload["method"] == "server/discover":
        return {
            "jsonrpc": "2.0",
            "id": payload["id"],
            "error": {"code": -32601, "message": "Method not found"},
        }
    return {"jsonrpc": "2.0", "id": payload["id"], "result": _rpc_result(payload)}


def test_public_requires_mcp_initialization_and_lists_tools_without_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    methods: list[str] = []
    events: list[setup_probe.MCPProbeProgress] = []

    async def progress(event: setup_probe.MCPProbeProgress) -> None:
        if event["stage"] == "authentication" and event["state"] == "pending":
            assert "initialize" in methods
            assert "tools/list" not in methods
        events.append(event)

    def respond(request: httpx2.Request) -> httpx2.Response:
        assert "authorization" not in request.headers
        if request.method == "DELETE":
            return httpx2.Response(204)
        if request.method == "GET":
            return httpx2.Response(405)
        payload = json.loads(request.content)
        methods.append(payload["method"])
        if "id" not in payload:
            return httpx2.Response(202)
        return httpx2.Response(200, json=_rpc_reply(payload))

    monkeypatch.setattr(
        setup_probe,
        "mcp_ssrf_httpx_client_factory",
        lambda **_: httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    )
    result = asyncio.run(
        setup_probe.probe_mcp_server("https://mcp.example/mcp", progress)
    )
    assert result.model_dump() == {
        "kind": "public",
        "transport": MCPTransport.STREAMABLE_HTTP,
        "tool_count": 1,
        "server_name": "Support tools",
    }
    assert methods == [
        "server/discover",
        "initialize",
        "notifications/initialized",
        "tools/list",
    ]
    assert [(event["stage"], event["state"]) for event in events] == [
        ("contacting_server", "pending"),
        ("contacting_server", "success"),
        ("authentication", "pending"),
        ("authentication", "success"),
    ]


def test_public_probe_counts_tools_across_large_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cursors: list[str | None] = []
    elapsed = 0.0

    def respond(request: httpx2.Request) -> httpx2.Response:
        nonlocal elapsed
        if request.method == "DELETE":
            return httpx2.Response(204)
        if request.method == "GET":
            return httpx2.Response(405)
        payload = json.loads(request.content)
        if "id" not in payload:
            return httpx2.Response(202)
        if payload["method"] != "tools/list":
            return httpx2.Response(200, json=_rpc_reply(payload))
        elapsed += 3
        cursor = (payload.get("params") or {}).get("cursor")
        cursors.append(cursor)
        tool = {
            "name": f"tool_{len(cursors)}",
            "description": "x" * (2 * 1024 * 1024),
            "inputSchema": {"type": "object"},
        }
        result: dict = {"tools": [tool]}
        if cursor != "p4":
            result["nextCursor"] = "" if cursor is None else f"p{len(cursors) + 1}"
        return httpx2.Response(
            200, json={"jsonrpc": "2.0", "id": payload["id"], "result": result}
        )

    monkeypatch.setattr(
        setup_probe,
        "mcp_ssrf_httpx_client_factory",
        lambda **_: httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    )

    async def probe() -> setup_probe.MCPSetupProbeResult:
        loop = asyncio.get_running_loop()
        clock = loop.time
        monkeypatch.setattr(loop, "time", lambda: clock() + elapsed)
        return await setup_probe.probe_mcp_server("https://mcp.example/mcp")

    result = asyncio.run(probe())
    assert result.model_dump() == {
        "kind": "public",
        "transport": MCPTransport.STREAMABLE_HTTP,
        "tool_count": 4,
        "server_name": "Support tools",
    }
    assert cursors == [None, "", "p3", "p4"]


def test_stream_close_cancels_inflight_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        cancelled = asyncio.Event()

        async def probe(_url: str, progress: setup_probe.Progress) -> None:
            try:
                await progress(
                    {
                        "type": "progress",
                        "stage": "contacting_server",
                        "state": "pending",
                    }
                )
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        monkeypatch.setattr(setup_probe, "probe_mcp_server", probe)
        stream = setup_probe.stream_mcp_probe("https://mcp.example/mcp")
        assert json.loads(await anext(stream))["state"] == "pending"
        await stream.aclose()
        assert cancelled.is_set()

    asyncio.run(run())


@pytest.mark.parametrize("failure", [None, "probe", "serialization"])
def test_stream_delivers_one_terminal_result_after_producer_failure(
    monkeypatch: pytest.MonkeyPatch, failure: str | None
) -> None:
    async def probe(
        _url: str, _progress: setup_probe.Progress
    ) -> setup_probe.MCPSetupProbeResult:
        if failure == "probe":
            raise RuntimeError("Probe failed")
        return setup_probe.MCPPublicProbeResult(
            transport=MCPTransport.STREAMABLE_HTTP,
            tool_count=1,
            server_name="Support tools",
        )

    def fail_serialization(*_: object, **__: object) -> None:
        raise ValueError("Serialization failed")

    monkeypatch.setattr(setup_probe, "probe_mcp_server", probe)
    if failure == "serialization":
        monkeypatch.setattr(
            setup_probe.MCPPublicProbeResult, "model_dump", fail_serialization
        )

    async def collect() -> list[dict]:
        return [
            json.loads(event)
            async for event in setup_probe.stream_mcp_probe("https://mcp.example/mcp")
        ]

    async def run() -> list[dict]:
        return await asyncio.wait_for(collect(), timeout=1)

    events = asyncio.run(run())
    assert len(events) == 1
    assert events[0]["type"] == "result"
    if failure is None:
        assert events[0]["result"] == {
            "kind": "public",
            "transport": "STREAMABLE_HTTP",
            "tool_count": 1,
            "server_name": "Support tools",
        }
    else:
        assert events[0]["result"] == {
            "kind": "unreachable",
            "reason": "connection_failed",
        }


@pytest.mark.parametrize("registration", [True, False])
def test_oauth_uses_post_challenge_and_only_reads_metadata(
    monkeypatch: pytest.MonkeyPatch, registration: bool
) -> None:
    requests: list[httpx2.Request] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        assert "authorization" not in request.headers
        if request.method == "POST":
            assert request.url.path == "/mcp"
            assert json.loads(request.content)["method"] in (
                "server/discover",
                "initialize",
            )
            return httpx2.Response(
                401,
                headers={
                    "WWW-Authenticate": 'Bearer resource_metadata="https://mcp.example/metadata"'
                },
            )
        assert request.method == "GET"
        if request.url.path == "/metadata":
            return httpx2.Response(
                200,
                json={
                    "resource": "https://mcp.example/mcp",
                    "authorization_servers": ["https://identity.example"],
                    "resource_name": "Example Tracker",
                },
            )
        return httpx2.Response(
            200,
            json={
                "issuer": "https://identity.example",
                "authorization_endpoint": "https://identity.example/authorize",
                "token_endpoint": "https://identity.example/token",
                "response_types_supported": ["code"],
                "registration_endpoint": "https://identity.example/register"
                if registration
                else None,
            },
        )

    def factory(**_: object) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(respond))

    monkeypatch.setattr(setup_probe, "mcp_ssrf_httpx_client_factory", factory)
    monkeypatch.setattr(oauth_discovery, "mcp_ssrf_httpx_client_factory", factory)
    result = asyncio.run(setup_probe.probe_mcp_server("https://mcp.example/mcp"))
    assert result.kind == "oauth"
    assert result.discovery.supports_automatic_registration is registration
    assert result.transport is None
    assert result.resource_name == "Example Tracker"
    # server/discover, then the initialize fallback.
    assert [(request.method, request.url.path) for request in requests] == [
        ("POST", "/mcp"),
        ("POST", "/mcp"),
        ("GET", "/metadata"),
        ("GET", "/.well-known/oauth-authorization-server"),
    ]


def test_missing_oauth_metadata_is_unknown_auth_not_public(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def respond(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(401 if request.url.path == "/mcp" else 404)

    def factory(**_: object) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(respond))

    monkeypatch.setattr(setup_probe, "mcp_ssrf_httpx_client_factory", factory)
    monkeypatch.setattr(oauth_discovery, "mcp_ssrf_httpx_client_factory", factory)
    result = asyncio.run(setup_probe.probe_mcp_server("https://mcp.example/mcp"))
    assert result.model_dump() == {
        "kind": "auth_unknown",
        "transport": None,
        "resource_name": None,
    }


def test_unknown_auth_keeps_the_resource_name_of_its_protected_resource_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/mcp":
            return httpx2.Response(401)
        if request.url.path == "/.well-known/oauth-protected-resource/mcp":
            return httpx2.Response(
                200,
                json={
                    "resource": "https://mcp.example/mcp",
                    "authorization_servers": ["https://identity.example"],
                    "resource_name": "Example Tracker",
                },
            )
        return httpx2.Response(404)

    def factory(**_: object) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(respond))

    monkeypatch.setattr(setup_probe, "mcp_ssrf_httpx_client_factory", factory)
    monkeypatch.setattr(oauth_discovery, "mcp_ssrf_httpx_client_factory", factory)
    result = asyncio.run(setup_probe.probe_mcp_server("https://mcp.example/mcp"))
    assert result.kind == "auth_unknown"
    assert result.resource_name == "Example Tracker"


@pytest.mark.parametrize("failure", ["html", "network", "blocked"])
def test_failure_is_safe_and_ssrf_block_never_falls_back(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    methods: list[str] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        methods.append(request.method)
        if failure == "blocked":
            raise SSRFException("private URL and secret response")
        if failure == "network":
            raise httpx2.ConnectError("private URL and secret response")
        return httpx2.Response(200, text="<html>private URL and secret response</html>")

    monkeypatch.setattr(
        setup_probe,
        "mcp_ssrf_httpx_client_factory",
        lambda **_: httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    )
    result = asyncio.run(setup_probe.probe_mcp_server("https://mcp.example/mcp"))
    assert result.model_dump() == {
        "kind": "unreachable",
        "reason": "blocked" if failure == "blocked" else "connection_failed",
    }
    assert "private" not in result.model_dump_json()
    # An HTML answer to server/discover is no MCP error, so the initialize
    # fallback runs too. A refused connection stops at once.
    assert (
        methods
        == {
            "blocked": ["POST"],
            "network": ["POST", "GET"],
            "html": ["POST", "POST", "GET"],
        }[failure]
    )


def test_compatible_sse_fallback_initializes_and_lists_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    messages: asyncio.Queue[bytes] = asyncio.Queue()
    requests: list[tuple[str, str]] = []

    class EventStream(httpx2.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"event: endpoint\ndata: /messages\n\n"
            while True:
                yield await messages.get()

    async def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append((request.method, request.url.path))
        if request.url.path == "/sse":
            if request.method == "POST":
                return httpx2.Response(405)
            return httpx2.Response(
                200, headers={"content-type": "text/event-stream"}, stream=EventStream()
            )
        assert request.url.path == "/messages"
        payload = json.loads(request.content)
        if "id" in payload:
            result = _rpc_reply(payload)
            await messages.put(
                f"event: message\ndata: {json.dumps(result)}\n\n".encode()
            )
        return httpx2.Response(202)

    monkeypatch.setattr(
        setup_probe,
        "mcp_ssrf_httpx_client_factory",
        lambda **_: httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    )
    result = asyncio.run(setup_probe.probe_mcp_server("https://mcp.example/sse"))
    assert result.kind == "public"
    assert result.transport == MCPTransport.SSE
    assert result.tool_count == 1
    assert requests[:3] == [("POST", "/sse"), ("POST", "/sse"), ("GET", "/sse")]


def test_protected_sse_message_endpoint_uses_its_oauth_challenge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[tuple[str, str]] = []

    class EventStream(httpx2.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"event: endpoint\ndata: /messages\n\n"
            await asyncio.Event().wait()

    async def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append((request.method, request.url.path))
        if request.url.path == "/sse":
            if request.method == "POST":
                return httpx2.Response(405)
            return httpx2.Response(
                200, headers={"content-type": "text/event-stream"}, stream=EventStream()
            )
        if request.url.path == "/messages":
            return httpx2.Response(
                401,
                headers={
                    "www-authenticate": 'Bearer resource_metadata="https://mcp.example/metadata"'
                },
            )
        if request.url.path == "/metadata":
            return httpx2.Response(
                200,
                json={
                    "resource": "https://mcp.example/sse",
                    "authorization_servers": ["https://identity.example"],
                },
            )
        return httpx2.Response(
            200,
            json={
                "issuer": "https://identity.example",
                "authorization_endpoint": "https://identity.example/authorize",
                "token_endpoint": "https://identity.example/token",
                "response_types_supported": ["code"],
                "client_id_metadata_document_supported": True,
            },
        )

    def factory(**_: object) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(respond))

    monkeypatch.setattr(setup_probe, "mcp_ssrf_httpx_client_factory", factory)
    monkeypatch.setattr(oauth_discovery, "mcp_ssrf_httpx_client_factory", factory)
    monkeypatch.setattr(
        oauth_discovery,
        "validated_mcp_oauth_client_metadata_url",
        lambda: "https://onyx.example/api/mcp/oauth/client-metadata",
    )
    result = asyncio.run(setup_probe.probe_mcp_server("https://mcp.example/sse"))
    assert result.kind == "oauth"
    assert result.transport == MCPTransport.SSE
    assert result.discovery.supports_automatic_registration is True
    assert requests == [
        ("POST", "/sse"),
        ("POST", "/sse"),
        ("GET", "/sse"),
        ("POST", "/messages"),
        ("GET", "/metadata"),
        ("GET", "/.well-known/oauth-authorization-server"),
        ("GET", "/authorize"),
    ]


@pytest.mark.parametrize("authorized", [True, False])
def test_probe_route_checks_permission_before_network(
    monkeypatch: pytest.MonkeyPatch, authorized: bool
) -> None:
    from unittest.mock import AsyncMock

    from fastapi import FastAPI
    from fastapi.routing import APIRoute
    from fastapi.testclient import TestClient

    from onyx.error_handling.error_codes import OnyxErrorCode
    from onyx.error_handling.exceptions import (
        OnyxError,
        register_onyx_exception_handlers,
    )
    from onyx.server.features.mcp import api

    app = FastAPI()
    app.include_router(api.router)
    register_onyx_exception_handlers(app)
    route = next(
        route
        for route in api.router.routes
        if isinstance(route, APIRoute) and route.path == "/mcp/probe"
    )
    dependency = route.dependant.dependencies[0].call
    assert dependency is not None

    def permission() -> None:
        if not authorized:
            raise OnyxError(OnyxErrorCode.INSUFFICIENT_PERMISSIONS)

    app.dependency_overrides[dependency] = permission
    probe = AsyncMock(return_value=setup_probe.MCPUnknownAuthProbeResult())
    monkeypatch.setattr(setup_probe, "probe_mcp_server", probe)
    with TestClient(app) as test_client:
        response = test_client.post(
            "/mcp/probe", json={"server_url": "https://mcp.example/mcp"}
        )
    assert response.status_code == (200 if authorized else 403)
    if authorized:
        assert probe.await_count == 1
        awaited = probe.await_args
        assert awaited is not None
        assert awaited.args[0] == "https://mcp.example/mcp"
        assert response.headers["X-Accel-Buffering"] == "no"
        assert response.headers["Cache-Control"] == "no-cache, no-transform"
        events = [json.loads(line) for line in response.text.splitlines()]
        assert events == [
            {
                "type": "result",
                "result": {
                    "kind": "auth_unknown",
                    "transport": None,
                    "resource_name": None,
                },
            }
        ]
    else:
        probe.assert_not_called()


_CHUNK = b" " * (1024 * 1024)


def _huge_answer(sent: list[int]) -> httpx2.Response:
    """A 64 MB JSON answer that counts in ``sent`` the bytes it sends."""

    class HugeBody(httpx2.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for _ in range(64):
                sent[0] += len(_CHUNK)
                yield _CHUNK

    return httpx2.Response(
        200, headers={"content-type": "application/json"}, stream=HugeBody()
    )


def test_probe_stops_reading_a_huge_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any user who can add integrations can probe a URL, so the probe must
    not read an unbounded body."""
    sent = [0]

    def respond(_request: httpx2.Request) -> httpx2.Response:
        return _huge_answer(sent)

    monkeypatch.setattr(
        setup_probe,
        "mcp_ssrf_httpx_client_factory",
        lambda **_: httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
    )
    result = asyncio.run(setup_probe.probe_mcp_server("https://mcp.example/mcp"))
    assert result.kind == "unreachable"
    # Each transport may read up to the limit and one chunk more.
    assert sent[0] <= 2 * (setup_probe.MAX_TOOL_LIST_BYTES + len(_CHUNK))


def test_probe_oauth_discovery_stops_reading_a_huge_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 401 sends the probe into OAuth discovery, whose metadata reads must
    have the same limit."""
    sent = [0]

    def respond(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/mcp":
            return httpx2.Response(
                401,
                headers={
                    "WWW-Authenticate": 'Bearer resource_metadata="https://mcp.example/metadata"'
                },
            )
        return _huge_answer(sent)

    def factory(**_: object) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(respond))

    monkeypatch.setattr(setup_probe, "mcp_ssrf_httpx_client_factory", factory)
    monkeypatch.setattr(oauth_discovery, "mcp_ssrf_httpx_client_factory", factory)
    result = asyncio.run(setup_probe.probe_mcp_server("https://mcp.example/mcp"))
    assert result.kind != "oauth"
    assert sent[0] <= oauth_discovery._MAX_DISCOVERY_BYTES + len(_CHUNK)


def test_a_bounded_client_asks_for_no_compression_and_refuses_a_compressed_body() -> (
    None
):
    """The limit counts bytes on the wire, and a small gzip body can decode
    to a very large one. The MCP SDK sends OAuth metadata requests that it
    builds itself, and those do not take the client headers."""
    seen: list[str | None] = []
    body = gzip.compress(b"0" * (16 * 1024 * 1024))

    def respond(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.headers.get("accept-encoding"))
        if request.url.path == "/plain":
            return httpx2.Response(200, content=b"{}")
        return httpx2.Response(200, headers={"content-encoding": "gzip"}, content=body)

    async def fetch(path: str) -> None:
        client = ResponseBudget(1024 * 1024).attach(
            httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        )
        async with client:
            request = httpx2.Request(
                "GET", f"https://mcp.example{path}", headers={"Accept-Encoding": "gzip"}
            )
            await client.send(request)

    asyncio.run(fetch("/plain"))
    with pytest.raises(ResponseTooLarge):
        asyncio.run(fetch("/gzip"))
    assert seen == ["identity", "identity"]
