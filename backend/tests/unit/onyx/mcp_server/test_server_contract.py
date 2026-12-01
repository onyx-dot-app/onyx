"""What MCP clients read from `initialize` and `tools/list`."""

import pytest
from fastmcp import Client

from onyx.mcp_server.api import mcp_server

# The tools without a typed output schema: they send their document or page
# text once, as text. `fetch` keeps both copies for OpenAI's search/fetch contract.
TEXT_ONLY_TOOLS = {"search_indexed_documents", "open_urls"}


@pytest.mark.asyncio
async def test_capabilities_claim_no_list_changes() -> None:
    async with Client(mcp_server) as client:
        capabilities = client.initialize_result.capabilities

    assert capabilities.tools is not None and not capabilities.tools.listChanged
    assert capabilities.prompts is not None and not capabilities.prompts.listChanged
    assert capabilities.resources is not None and not capabilities.resources.listChanged


@pytest.mark.asyncio
async def test_every_other_tool_declares_a_typed_output_schema() -> None:
    async with Client(mcp_server) as client:
        tools = await client.list_tools()

    for tool in tools:
        if tool.name in TEXT_ONLY_TOOLS:
            assert tool.outputSchema is None, tool.name
            continue
        schema = tool.outputSchema
        assert schema is not None, tool.name
        # A bare object schema gives a client no structure to type.
        assert schema.get("properties"), tool.name
