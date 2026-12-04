"""A pre-2026 MCP server for the protocol version tests.

The tests run it with FastMCP 3.4.10 (mcp 1.30), which negotiates protocol
2025-11-25 through `initialize` and does not know `server/discover`.
Usage: python legacy_mcp_server.py PORT http|sse
"""

import sys

from fastmcp import Context, FastMCP

mcp = FastMCP("Legacy server")


@mcp.tool
def hello(name: str) -> str:
    """Say hi."""
    return f"Hello, {name}!"


@mcp.tool
def elicitation_offered(ctx: Context) -> str:
    """Whether the client offered elicitation in its handshake."""
    params = ctx.session.client_params
    offered = params is not None and params.capabilities.elicitation is not None
    return "offered" if offered else "not offered"


if __name__ == "__main__":
    port = int(sys.argv[1])
    transport = sys.argv[2]
    mcp.run(
        transport="sse" if transport == "sse" else "http",
        host="127.0.0.1",
        port=port,
        path="/sse" if transport == "sse" else "/mcp",
    )
