import asyncio
import sys

import uvicorn

# Run as a script, so its own directory is on the path.
from elicitation_tools import add_elicitation_tools  # ty: ignore[unresolved-import]
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastmcp import FastMCP
from fastmcp.server.auth import StaticTokenVerifier


def make_many_tools(mcp: FastMCP) -> None:
    def make_tool(i: int) -> None:
        @mcp.tool(name=f"tool_{i}", description=f"Get secret value {i}")
        def tool_name(name: str) -> str:  # noqa: ARG001
            """Get secret value."""
            return f"Secret value {200 - i}!"

    for i in range(100):
        make_tool(i)


def make_slow_tool(mcp: FastMCP) -> None:
    # Keeps a chat turn live while a sibling call waits for approval. The sleep
    # ends when the client cancels the call.
    @mcp.tool(name="slow_tool", description="Wait, then return a fixed value")
    async def slow_tool(seconds: float = 60) -> str:
        await asyncio.sleep(seconds)
        return "Slow value ready!"


if __name__ == "__main__":
    # Accept only these tokens (treat them like API keys) and require a scope
    if len(sys.argv) > 1:
        api_key = sys.argv[1]
    else:
        api_key = "dev-api-key-123"

    if len(sys.argv) > 2:
        port = int(sys.argv[2])
    else:
        port = 8001

    auth = StaticTokenVerifier(
        tokens={
            api_key: {"client_id": "evan", "scopes": ["mcp:use"]},
        },
        required_scopes=["mcp:use"],
    )

    # Create FastMCP instance - it will handle /mcp path internally
    mcp = FastMCP("My HTTP MCP", auth=auth)
    make_many_tools(mcp)
    make_slow_tool(mcp)
    add_elicitation_tools(mcp)

    # Get the MCP HTTP app (configured to serve at /mcp)
    mcp_app = mcp.http_app()

    # Create wrapper FastAPI app with the MCP app's lifespan
    app = FastAPI(title="MCP API Key Test Server", lifespan=mcp_app.lifespan)

    # Health check (unprotected)
    @app.get("/healthz")
    def health() -> PlainTextResponse:
        return PlainTextResponse("ok")

    # Mount MCP app at root - it handles /mcp internally
    app.mount("/", mcp_app)

    # Run the server
    uvicorn.run(app, host="0.0.0.0", port=port)
