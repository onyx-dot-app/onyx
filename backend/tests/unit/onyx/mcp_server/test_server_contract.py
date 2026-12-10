"""What MCP clients read from `tools/list`."""

import pytest
from fastmcp import Client

from onyx.mcp_server.api import mcp_server

# The tools without a typed output schema: they send their document or page
# text once, as text.
TEXT_ONLY_TOOLS = {"search_indexed_documents", "open_urls"}


@pytest.mark.asyncio
async def test_every_other_tool_declares_a_typed_output_schema() -> None:
    async with Client(mcp_server) as client:
        tools = await client.list_tools()

    for tool in tools:
        if tool.name in TEXT_ONLY_TOOLS:
            assert tool.output_schema is None, tool.name
            continue
        schema = tool.output_schema
        assert schema is not None, tool.name
        # A bare object schema gives a client no structure to type.
        assert schema.get("properties"), tool.name
