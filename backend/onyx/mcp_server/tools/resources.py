"""Tool that reads a resource, for clients that give their model only tools."""

import time

from fastmcp import Context
from fastmcp.exceptions import NotFoundError, ResourceError, ToolError
from fastmcp.resources.base import InputRequiredResourceResult
from fastmcp.tools import ToolResult
from mcp.shared.exceptions import MCPError
from mcp.types import ToolAnnotations

from onyx.mcp_server.api import mcp_server
from onyx.mcp_server.tools.common import tool_error
from onyx.server.metrics.mcp_common import MCPToolCallStatus
from onyx.server.metrics.mcp_server import (
    MCPServerToolName,
    record_mcp_server_tool_outcome,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()


@mcp_server.tool(
    title="Read an Onyx document, skill file or list",
    annotations=ToolAnnotations(
        read_only_hint=True, idempotent_hint=True, open_world_hint=False
    ),
)
async def read_resource(uri: str, ctx: Context) -> ToolResult:
    """
    Read one resource of this server by its URI. Use it when your client has
    no other way to read MCP resources.

    - `onyx://documents/...`: the whole text of a document. Take the URI from
      the `uri` of a `search_indexed_documents` result.
    - `skill://onyx/use-onyx/SKILL.md`: the guide to work with Onyx.
    - `skill://<name>/SKILL.md`: one of the user's custom skills. In the name,
      write `/` for `:`. The files it names are next to it.
    - `resource://skills`, `resource://agents`, `resource://document_sets`,
      `resource://indexed_sources`: the values the other tools take.
    """
    start = time.monotonic()
    outcome = MCPToolCallStatus.ERROR
    try:
        result = await ctx.fastmcp.read_resource(uri)
        if isinstance(result, InputRequiredResourceResult):
            raise tool_error({"error": f"{uri} needs input that a tool cannot give."})
        texts = [item.content for item in result.contents]
        if not all(isinstance(text, str) for text in texts):
            raise tool_error({"error": f"{uri} is a binary file and has no text."})
        outcome = MCPToolCallStatus.SUCCESS
        # Text alone: a document must not be sent a second time as
        # structuredContent.
        return ToolResult(content="\n".join(str(text) for text in texts))
    except ToolError:
        raise
    except (MCPError, NotFoundError, ResourceError) as err:
        raise tool_error({"error": str(err)}) from err
    except Exception as err:
        logger.error("Onyx MCP Server: read resource error: %s", err, exc_info=True)
        raise tool_error({"error": f"Reading {uri} failed: {err}"}) from err
    finally:
        record_mcp_server_tool_outcome(MCPServerToolName.READ_RESOURCE, start, outcome)
