"""Tool registrations for the Onyx MCP server."""

# Import tool modules so decorators execute when the package is imported.
from onyx.mcp_server.tools import (
    chat,  # noqa: F401
    resources,  # noqa: F401
    search,  # noqa: F401
    skills,  # noqa: F401
)
