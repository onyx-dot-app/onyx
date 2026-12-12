"""MCP servers that tests serve in this process, on a free local port."""

import asyncio
import socket
import threading
from collections.abc import AsyncIterator, Generator, Mapping
from contextlib import asynccontextmanager, contextmanager
from typing import Any

import uvicorn
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from tests.integration.mock_services.mcp_test_server.run_mcp_server_confirm import (
    ConfirmRound,
)


@contextmanager
def serve_asgi(app: ASGIApp) -> Generator[str, None, None]:
    """Serve ``app`` and yield its base URL, such as ``http://127.0.0.1:1234``."""
    # The server takes the bound socket, so no other process can take the port.
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    )
    # Connections wait in the backlog until the server accepts them.
    sock.listen()
    thread = threading.Thread(
        target=lambda: asyncio.run(server.serve(sockets=[sock])), daemon=True
    )
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()


def lowlevel_http_app(server: Server) -> Starlette:
    """A stateless streamable HTTP app for a low-level server, at ``/mcp``."""
    manager = StreamableHTTPSessionManager(app=server, stateless=True)

    async def handle(scope: Scope, receive: Receive, send: Send) -> None:
        await manager.handle_request(scope, receive, send)

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        async with manager.run():
            yield

    return Starlette(routes=[Mount("/mcp", app=handle)], lifespan=lifespan)


def request_header(ctx: ServerRequestContext[Any], name: str) -> str | None:
    """A header of the HTTP request that an MCP request came in."""
    request = ctx.request
    return request.headers.get(name) if isinstance(request, Request) else None


def raw_results_app(
    results: Mapping[str, dict[str, Any]],
    output_schemas: Mapping[str, dict[str, Any]] | None = None,
    calls: list[dict[str, Any]] | None = None,
) -> Starlette:
    """A stateless MCP server that answers JSON, at ``/mcp``. ``tools/call``
    of a name returns ``results[name]`` as it is, so a test can send what the
    SDK types cannot build, such as structured content that is an array.
    ``tools/list`` declares ``output_schemas[name]`` for a name. ``calls``
    gets the params of each ``tools/call``."""

    async def handle(request: Request) -> Response:
        message = await request.json()
        method = message.get("method")
        if "id" not in message:
            return Response(status_code=202)
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "raw results", "version": "1"},
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": name,
                        "inputSchema": {"type": "object"},
                        **(
                            {"outputSchema": output_schemas[name]}
                            if output_schemas and name in output_schemas
                            else {}
                        ),
                    }
                    for name in results
                ]
            }
        elif method == "tools/call":
            if calls is not None:
                calls.append(message["params"])
            result = results[message["params"]["name"]]
        else:
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32601, "message": "Method not found"},
                }
            )
        return JSONResponse({"jsonrpc": "2.0", "id": message["id"], "result": result})

    return Starlette(routes=[Route("/mcp", handle, methods=["POST"])])


class ConfirmServer:
    """A running `confirm_app` and the requests that it got."""

    def __init__(self, url: str, rounds: list[ConfirmRound]) -> None:
        self.url = url
        self.rounds = rounds

    def round_dumps(self) -> list[dict[str, Any]]:
        return [entry.model_dump(mode="json") for entry in self.rounds]
