"""Resource registrations for the Onyx MCP server."""

# Import resource modules so decorators execute when the package loads.
from onyx.mcp_server.resources import (
    agents,  # noqa: F401
    document_sets,  # noqa: F401
    documents,  # noqa: F401
    indexed_sources,  # noqa: F401
    skills,  # noqa: F401
)
