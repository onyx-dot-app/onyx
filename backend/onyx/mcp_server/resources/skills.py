"""Resource exposing the chat skills the current user can run."""

from __future__ import annotations

import json

from onyx.mcp_server.api import mcp_server
from onyx.mcp_server.utils import get_accessible_skills, require_access_token
from onyx.utils.logger import setup_logger

logger = setup_logger()


@mcp_server.resource(
    "resource://skills",
    name="skills",
    description=(
        "Enumerate the Onyx skills the current user can run. Pass a returned "
        "`name` as the `skill` argument of the `run_skill` tool."
    ),
    mime_type="application/json",
)
async def skills_resource() -> str:
    """Return the skills the user can run."""

    access_token = require_access_token()

    skills = await get_accessible_skills(access_token)

    logger.info(
        "Onyx MCP Server: skills resource returning %s entries",
        len(skills),
    )

    return json.dumps([entry.model_dump(mode="json") for entry in skills])
