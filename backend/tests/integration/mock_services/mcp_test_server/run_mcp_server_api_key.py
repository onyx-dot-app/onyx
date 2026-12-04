import asyncio
import sys

import uvicorn

# Run as a script, so its own directory is on the path.
from elicitation_tools import add_elicitation_tools  # ty: ignore[unresolved-import]
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastmcp import FastMCP
from fastmcp.server.auth import StaticTokenVerifier
from mcp.types import (
    CompletionArgument,
    CompletionContext,
    PromptReference,
    ResourceTemplateReference,
)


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


TICKET_IDS = ["ticket-alpha", "ticket-beta"]


def make_context(mcp: FastMCP) -> None:
    """A resource, a resource template and a prompt for Chat, with argument
    completion. Templates and prompts echo their arguments, so a test can
    find the text in the model request."""

    @mcp.resource(
        "notes://release-notes",
        name="release-notes",
        title="Release Notes",
        description="The latest release notes",
        mime_type="text/markdown",
    )
    def release_notes() -> str:
        return "# Release notes\nThe printer works again."

    @mcp.resource(
        "tickets://{ticket_id}",
        name="ticket",
        title="Ticket",
        description="One support ticket",
        mime_type="text/plain",
    )
    def ticket(ticket_id: str) -> str:
        return f"Ticket {ticket_id}: the printer is on fire."

    @mcp.prompt(name="summarize_ticket", title="Summarize Ticket")
    def summarize_ticket(ticket_id: str) -> str:
        return f"Summarize the ticket {ticket_id} in one line."

    @mcp.completion
    def complete(
        ref: PromptReference | ResourceTemplateReference,  # noqa: ARG001
        argument: CompletionArgument,
        context: CompletionContext | None,  # noqa: ARG001
    ) -> list[str]:
        if argument.name != "ticket_id":
            return []
        return [ticket_id for ticket_id in TICKET_IDS if argument.value in ticket_id]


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
    make_context(mcp)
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
