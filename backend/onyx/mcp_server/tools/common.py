"""Helpers that the MCP tools share: backend calls, errors and name lookup."""

from collections.abc import Iterable
from typing import Any, TypeVar

import httpx
import pydantic_core
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.auth import AccessToken
from pydantic import BaseModel

from onyx.configs.app_configs import MCP_SERVER_API_REQUEST_TIMEOUT_SECONDS
from onyx.mcp_server.utils import (
    AgentEntry,
    SkillEntry,
    get_accessible_agents,
    get_http_client,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()

NamedEntryT = TypeVar("NamedEntryT", AgentEntry, SkillEntry)


async def post_model(
    url: str,
    body: BaseModel,
    access_token: AccessToken,
    timeout_seconds: float | None = None,
) -> httpx.Response:
    """POST a Pydantic model as JSON to the Onyx backend."""
    return await get_http_client().post(
        url,
        content=body.model_dump_json(exclude_unset=True),
        headers={
            "Authorization": f"Bearer {access_token.token}",
            "Content-Type": "application/json",
        },
        timeout=httpx.Timeout(
            float(MCP_SERVER_API_REQUEST_TIMEOUT_SECONDS)
            if timeout_seconds is None
            else timeout_seconds,
            connect=10.0,
        ),
    )


def extract_error_detail(response: httpx.Response) -> str:
    """Extract a human-readable error message from a failed backend response.

    The backend returns OnyxError responses as
    ``{"error_code": "...", "detail": "..."}``.
    """
    try:
        body = response.json()
        if detail := body.get("detail"):
            return str(detail)
    except Exception as exc:
        logger.debug("Onyx MCP Server: error body was not JSON (%s)", exc)
    return f"Request failed with status {response.status_code}"


def error_payload(error: str) -> dict[str, Any]:
    """Build the standard MCP error response envelope used by every tool."""
    return {"error": error, "results": []}


def tool_error(payload: dict[str, Any]) -> ToolError:
    """A failed call: the client gets isError with the error envelope as text."""
    return ToolError(pydantic_core.to_json(payload, fallback=str).decode())


# Listing the whole inventory duplicates the matching resource and costs tokens
# on every failed call, so only name the alternatives while that is cheap.
_MAX_NAMES_IN_ERROR = 10


def match_by_name(name: str, entries: list[NamedEntryT]) -> list[NamedEntryT]:
    """Match entries by name, preferring an exact hit over a case-fold one."""
    exact = [entry for entry in entries if entry.name == name]
    if exact:
        return exact
    folded = name.casefold()
    return [entry for entry in entries if entry.name.casefold() == folded]


def unknown_value_error(
    kind: str, supplied: str, available: Iterable[str], discover: str
) -> str:
    """Explain an unusable filter value, naming the alternatives while cheap.

    The call fails rather than dropping the filter, because a silently widened
    search is indistinguishable from a correctly scoped one.
    """
    names = sorted(available)
    if not names:
        return f"{kind} '{supplied}' not found. None are accessible to this user."

    if len(names) <= _MAX_NAMES_IN_ERROR:
        return f"{kind} '{supplied}' not found. Available: {', '.join(names)}."

    return (
        f"{kind} '{supplied}' not found — it may have been renamed or removed. "
        f"{discover}"
    )


class FilterError(Exception):
    """A filter value the caller supplied that cannot be honoured.

    Carries a caller-facing message that goes back verbatim. Anything else —
    a failed lookup, an unexpected error — falls through to the tool's generic
    handler instead, which is what makes this type worth distinguishing.
    """


async def resolve_agent(agent: str, access_token: AccessToken) -> int:
    """Resolve an agent name to its persona id."""
    accessible_agents = await get_accessible_agents(access_token)
    matches = match_by_name(agent, accessible_agents)
    if not matches:
        raise FilterError(
            unknown_value_error(
                "Agent",
                agent,
                (entry.name for entry in accessible_agents),
                "Read the `agents` resource for the current list.",
            )
        )
    if len(matches) > 1:
        raise FilterError(
            f"Agent name '{agent}' is ambiguous: {len(matches)} accessible "
            "agents share it. Ask the user which one they mean."
        )
    return matches[0].id
