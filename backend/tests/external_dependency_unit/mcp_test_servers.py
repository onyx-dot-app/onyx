"""MCP servers that tests serve in this process, on a free local port."""

import asyncio
import socket
import threading
from collections.abc import AsyncIterator, Generator
from contextlib import asynccontextmanager, contextmanager

import uvicorn
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.routing import Mount
from starlette.types import ASGIApp, Receive, Scope, Send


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


def request_header(server: Server, name: str) -> str | None:
    """A header of the HTTP request that the current MCP request came in."""
    request = server.request_context.request
    return request.headers.get(name) if isinstance(request, Request) else None
