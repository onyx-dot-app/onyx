"""A minimal MCP server: JSON-RPC over streamable HTTP, answered with
``application/json``. It has one read-only tool, ``whoami``, which returns the
account of the token. It needs no MCP library, so the Docker image needs no new
package."""

import json
from typing import Any

from fastapi import Response
from fastapi.responses import JSONResponse

_PROTOCOL_VERSION = "2025-06-18"
_TOOLS = [
    {
        "name": "whoami",
        "description": "The Google account of the signed-in user.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True},
    }
]


def _result(request_id: Any, result: dict[str, Any]) -> Response:
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "result": result})


def _error(request_id: Any, code: int, message: str) -> Response:
    return JSONResponse(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": message},
        }
    )


def mcp_answer(body: bytes, email: str, calls: list[dict[str, str]]) -> Response:
    try:
        message = json.loads(body) if body else None
    except ValueError:
        message = None
    if not isinstance(message, dict):
        return _error(None, -32700, "Parse error")
    method = str(message.get("method", ""))
    calls.append({"email": email, "method": method})
    if "id" not in message:
        # A notification, such as notifications/initialized.
        return Response(status_code=202)
    request_id = message["id"]
    params = message.get("params") or {}
    if method == "initialize":
        return _result(
            request_id,
            {
                "protocolVersion": params.get("protocolVersion", _PROTOCOL_VERSION),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "Mock Google Drive", "version": "1.0"},
            },
        )
    if method == "ping":
        return _result(request_id, {})
    if method == "tools/list":
        return _result(request_id, {"tools": _TOOLS})
    if method == "tools/call" and params.get("name") == "whoami":
        return _result(
            request_id, {"content": [{"type": "text", "text": email}], "isError": False}
        )
    return _error(request_id, -32601, f"Method not found: {method}")
