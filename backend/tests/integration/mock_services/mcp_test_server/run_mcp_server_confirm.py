"""A 2026-07-28 MCP server whose `send_message` tool confirms each call with
a form (MCP elicitation), as Google's servers do. The MCP endpoint is
`/mcp` and needs no token.

Run it::

    uv run python run_mcp_server_confirm.py 8009

Test routes:
  GET  /healthz       ok
  GET  /test/status   `confirm_rounds`: each request of a `send_message` call
  POST /test/reset    forget the requests
"""

import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import (
    CallToolResult,
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitResult,
    InputRequiredResult,
    TextContent,
    ToolAnnotations,
)
from pydantic import BaseModel
from starlette.applications import Starlette

# The form of a confirmation, as Google's servers ask it: one approval choice.
CONFIRM_REQUEST_KEY = "approval"
CONFIRM_FORM: dict[str, Any] = {
    "type": "object",
    "properties": {
        "approval_choice": {
            "type": "string",
            "title": "Approval choice",
            "enum": ["ALLOW_ONCE", "DENY_ONCE"],
            "enumNames": ["Allow once", "Deny"],
        }
    },
    "required": ["approval_choice"],
}


class ConfirmRound(BaseModel):
    """One request of a `send_message` call of `confirm_app`: its arguments,
    the form's round that it answers (0 for the first request) and the
    answer."""

    tool: str
    arguments: dict[str, Any]
    round: int
    response: dict[str, Any] | None
    # The elicitation capability that the client declared on the request.
    elicitation: dict[str, Any] | None
    ran: bool


def confirm_app(rounds: list[ConfirmRound]) -> Starlette:
    """A stateless 2026-07-28 MCP server at ``/mcp`` whose `send_message` asks
    the user to confirm with a form, as Google's servers do: it returns an
    InputRequiredResult with an `approval_choice` form and a sealed request
    state, `forms` times. Each retry must carry the arguments of the first
    call; an answer other than `ALLOW_ONCE` gives Google's `UserDeniedAction`
    error. `rounds` gets each request."""
    server = MCPServer("Mock Confirm")

    @server.tool(
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True),
        structured_output=False,
    )
    def send_message(
        to: str, body: str, ctx: Context, forms: int = 1
    ) -> CallToolResult | InputRequiredResult:
        """Send a message once the user confirms it."""
        arguments = {"to": to, "body": body, "forms": forms}
        state = json.loads(ctx.request_state) if ctx.request_state else None
        answer = (ctx.input_responses or {}).get(CONFIRM_REQUEST_KEY)
        form_round = state["round"] if state is not None else 0
        capabilities = ctx.client_capabilities
        declared = capabilities.elicitation if capabilities is not None else None
        record = ConfirmRound(
            tool="send_message",
            arguments=arguments,
            round=form_round,
            response=answer.model_dump(mode="json")
            if isinstance(answer, ElicitResult)
            else None,
            elicitation=declared.model_dump(mode="json", exclude_none=True)
            if declared is not None
            else None,
            ran=False,
        )
        rounds.append(record)
        if declared is None or declared.form is None:
            return CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text="MissingRequiredClientCapability: form elicitation",
                    )
                ],
                is_error=True,
            )
        if state is not None and state["arguments"] != arguments:
            return CallToolResult(
                content=[TextContent(type="text", text="The arguments changed.")],
                is_error=True,
            )
        if state is not None and not (
            isinstance(answer, ElicitResult)
            and answer.action == "accept"
            and (answer.content or {}).get("approval_choice") == "ALLOW_ONCE"
        ):
            return CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text="UserDeniedAction: the user did not allow the action.",
                    )
                ],
                is_error=True,
            )
        if form_round < forms:
            return InputRequiredResult(
                input_requests={
                    CONFIRM_REQUEST_KEY: ElicitRequest(
                        params=ElicitRequestFormParams(
                            message=f"**Send a message**\n\n- To: {to}\n- Round: "
                            f"{form_round + 1}",
                            requested_schema=CONFIRM_FORM,
                        )
                    )
                },
                request_state=json.dumps(
                    {"round": form_round + 1, "arguments": arguments}
                ),
            )
        record.ran = True
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps({"sent_to": to}))]
        )

    # The server answers on any host name that a test gives it.
    return server.streamable_http_app(
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )


def build_app(rounds: list[ConfirmRound]) -> FastAPI:
    """`confirm_app` with the test routes."""
    mcp_app = confirm_app(rounds)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        async with mcp_app.router.lifespan_context(mcp_app):
            yield

    app = FastAPI(title="MCP confirm test server", lifespan=lifespan)

    @app.get("/healthz")
    def health() -> PlainTextResponse:
        return PlainTextResponse("ok")

    @app.get("/test/status")
    def status() -> dict[str, list[ConfirmRound]]:
        return {"confirm_rounds": rounds}

    @app.post("/test/reset")
    def reset() -> None:
        rounds.clear()

    app.mount("/", mcp_app)
    return app


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8009
    uvicorn.run(build_app([]), host="0.0.0.0", port=port)
