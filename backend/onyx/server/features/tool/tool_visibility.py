"""Tool visibility configuration and utility functions."""

from __future__ import annotations

from pydantic import BaseModel

from onyx.db.models import Tool
from onyx.tools.constants import MEMORY_TOOL_ID, OPEN_URL_TOOL_ID


def is_openapi_tool(tool: Tool) -> bool:
    return (
        isinstance(tool.openapi_schema, dict)
        and tool.in_code_tool_id is None
        and tool.mcp_server_id is None
    )


def is_default_chat_tool_selected(tool: Tool) -> bool:
    """Keep legacy disabled OpenAPI attachments off default Chat until selected."""
    return not is_openapi_tool(tool) or tool.enabled


OKTA_PROFILE_TOOL_ID = "OktaProfileTool"


class ToolVisibilitySettings(BaseModel):
    """Configuration for tool visibility across different UI contexts."""

    chat_selectable: bool = True
    agent_creation_selectable: bool = True
    default_enabled: bool = False
    expose_to_frontend: bool = True


# Centralized configuration for tool visibility across different contexts
# This allows for easy extension with new tools that need custom visibility rules
TOOL_VISIBILITY_CONFIG: dict[str, ToolVisibilitySettings] = {
    OPEN_URL_TOOL_ID: ToolVisibilitySettings(
        chat_selectable=False,
        agent_creation_selectable=True,
        default_enabled=True,
        expose_to_frontend=True,
    ),
    OKTA_PROFILE_TOOL_ID: ToolVisibilitySettings(
        chat_selectable=False,
        agent_creation_selectable=False,
        default_enabled=False,
        expose_to_frontend=False,
    ),
    MEMORY_TOOL_ID: ToolVisibilitySettings(
        chat_selectable=False,
        agent_creation_selectable=False,
        default_enabled=False,
        expose_to_frontend=False,
    ),
}


def should_expose_tool_to_fe(tool: Tool) -> bool:
    """Return True when the given tool should be sent to the frontend."""
    if tool.in_code_tool_id is None:
        return True

    config = TOOL_VISIBILITY_CONFIG.get(tool.in_code_tool_id)
    return config.expose_to_frontend if config else True


def get_tool_visibility_config(tool: Tool) -> ToolVisibilitySettings | None:
    """Get visibility configuration for a tool, or None if not configured."""
    if tool.in_code_tool_id is None:
        return None
    return TOOL_VISIBILITY_CONFIG.get(tool.in_code_tool_id)
