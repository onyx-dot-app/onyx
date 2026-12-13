"""Static MCP discovery data and a recorded-style result for the prompt visualizer."""

import json
from pathlib import Path
from typing import NamedTuple

from mcp.types import Tool as MCPDefinition
from pydantic import JsonValue, TypeAdapter

from onyx.integrations.kinds.mcp_server import mcp_action_specs
from onyx.integrations.models import CallCredentials, McpEndpoint
from onyx.llm.models import ToolCall, ToolResultMessage
from onyx.tools.models import CustomToolCallSummary
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool

SERVER_NAME = "release_desk"
SERVER_DESCRIPTION = (
    "Rollout status, release checks, deployment history and on-call contacts."
)
INTEGRATION_ID = 42
SAMPLE_RELEASE = "REL-1042"


class ReleaseDesk(NamedTuple):
    tools: tuple[MCPTool, ...]
    call: ToolCall
    result: ToolResultMessage


def sample_release_desk() -> ReleaseDesk:
    definitions = TypeAdapter(list[MCPDefinition]).validate_json(
        Path(__file__).with_name("release_desk_tools.json").read_bytes()
    )
    actions = mcp_action_specs(
        definitions,
        McpEndpoint(
            mcp_server_id=0,
            name=SERVER_NAME,
            url="https://release-desk.invalid/mcp",
            transport=None,
        ),
    )
    credentials = CallCredentials(
        integration_id=INTEGRATION_ID,
        auth_method=None,
        connection_id=None,
        connection_user_id=None,
        headers={},
    )
    tools = tuple(
        MCPTool(
            mcp_server_id=0,
            integration_id=INTEGRATION_ID,
            integration_name=SERVER_NAME,
            namespace_description=SERVER_DESCRIPTION,
            server_name=SERVER_NAME,
            server_url="https://release-desk.invalid/mcp",
            transport=None,
            action_id=action_id,
            tool_name=action.key,
            tool_description=action.description or "",
            tool_definition=action.input_schema or {},
            output_schema=action.output_schema,
            acting_user_id=None,
            credentials=credentials,
        )
        for action_id, action in enumerate(actions, start=1)
    )
    tool = next(t for t in tools if t.code_mode_function_name.name == "get_release")
    call = ToolCall(
        id="call_1", name=tool.name, arguments={"release_id": SAMPLE_RELEASE}
    )
    release: dict[str, JsonValue] = {
        "id": SAMPLE_RELEASE,
        "service": "search-api",
        "version": "2.8.0",
        "stage": "canary",
        "owner": "Alex Morgan",
    }
    output: dict[str, JsonValue] = {"tool_result": release}
    return ReleaseDesk(
        tools,
        call,
        ToolResultMessage(
            tool_call_id=call.id,
            tool_name=call.name,
            content=json.dumps(output),
            details=CustomToolCallSummary(
                tool_name=tool.name,
                response_type="json",
                tool_result=output,
                call_result={
                    "content": [{"type": "text", "text": json.dumps(release)}],
                    "structuredContent": release,
                    "isError": False,
                },
            ),
        ),
    )
