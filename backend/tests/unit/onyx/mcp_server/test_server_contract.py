"""What MCP clients read when they connect."""

import re

import pytest
from fastmcp import Client
from mcp.types import TextResourceContents

from onyx.mcp_server.api import MCP_SERVER_INSTRUCTIONS, mcp_server

# The tools without a typed output schema: they send their document or page
# text once, as text.
TEXT_ONLY_TOOLS = {"search_indexed_documents", "open_urls", "read_resource"}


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


def test_instructions_fit_the_clients_that_keep_512_characters() -> None:
    assert len(MCP_SERVER_INSTRUCTIONS) <= 512


@pytest.mark.asyncio
async def test_the_guide_names_only_tools_that_exist() -> None:
    async with Client(mcp_server) as client:
        tools = {tool.name for tool in await client.list_tools()}
        (guide,) = await client.read_resource("skill://onyx/use-onyx/SKILL.md")

    assert isinstance(guide, TextResourceContents)
    named = set(re.findall(r"`([a-z]+(?:_[a-z]+)+)`", guide.text))
    fields = {
        "source_types",
        "document_set_names",
        "time_cutoff",
        "updated_at",
        "chat_url",
        "approval_note",
    }
    assert named - fields == tools
