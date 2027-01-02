"""Utility helpers for the Onyx MCP server."""

from __future__ import annotations

from base64 import b64decode
from typing import TypeVar
from urllib.parse import quote
from uuid import UUID

import httpx
from fastmcp.server.auth.auth import AccessToken
from fastmcp.server.dependencies import get_access_token
from pydantic import BaseModel, TypeAdapter

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import build_api_server_url_for_http_requests


class DocumentSetEntry(BaseModel):
    """Minimal document-set shape surfaced to MCP clients.

    Projected from the backend's DocumentSetSummary to avoid coupling MCP to
    admin-only fields (cc-pair summaries, federated connectors, etc.).
    """

    name: str
    description: str | None = None


class AgentEntry(BaseModel):
    """Minimal agent (persona) shape surfaced to MCP clients.

    Projected from the backend's MinimalPersonaSnapshot to keep MCP decoupled
    from chat-UI fields (tools, starter messages, icons, ...).
    """

    id: int
    name: str
    description: str | None = None


class SkillEntry(BaseModel):
    """Minimal chat skill shape surfaced to MCP clients, projected from the
    backend's ChatSkill."""

    name: str
    description: str


class ChatSkillEntry(SkillEntry):
    version_id: UUID
    path: str
    built_in_skill_id: str | None = None


class _ChatSkillFiles(BaseModel):
    version_id: UUID
    files: dict[str, str]


logger = setup_logger()

EntryT = TypeVar("EntryT", bound=BaseModel)

DOCUMENT_URI_PREFIX = "onyx://documents/"


def api_url(route: str) -> str:
    """The API server URL of a route, such as `/search`."""
    return f"{build_api_server_url_for_http_requests(respect_env_override_if_set=True)}{route}"


def document_uri(document_id: str) -> str:
    """The `document` resource URI. Document ids often hold "/", so the id is
    percent-encoded as RFC 6570 simple expansion does."""
    return DOCUMENT_URI_PREFIX + quote(document_id, safe="")


_http_client: httpx.AsyncClient | None = None


def require_access_token() -> AccessToken:
    """
    Get and validate the access token from the current request.

    Raises:
        ValueError: If no access token is present in the request.

    Returns:
        AccessToken: The validated access token.
    """
    access_token = get_access_token()
    if not access_token:
        raise ValueError(
            "MCP Server requires an Onyx access token to authenticate your request"
        )
    return access_token


def get_http_client() -> httpx.AsyncClient:
    """Return a shared async HTTP client."""
    global _http_client
    if _http_client is None:
        _http_client = httpx.AsyncClient(timeout=60.0)
    return _http_client


async def shutdown_http_client() -> None:
    """Close the shared HTTP client when the server shuts down."""
    global _http_client
    if _http_client is not None:
        await _http_client.aclose()
        _http_client = None


async def get_indexed_sources(
    access_token: AccessToken,
) -> list[str]:
    """
    Fetch indexed document sources for the current user/tenant.

    Returns:
        List of indexed source strings. Empty list if no sources are indexed.
    """
    headers = {"Authorization": f"Bearer {access_token.token}"}
    try:
        response = await get_http_client().get(
            api_url("/manage/indexed-sources"),
            headers=headers,
            params={"include_ingestion_api": "true"},
        )
        response.raise_for_status()
        payload = response.json()
        sources = payload.get("sources", [])
        if not isinstance(sources, list):
            raise ValueError("Unexpected response shape for indexed sources")
        return [str(source) for source in sources]
    except (httpx.HTTPStatusError, httpx.RequestError, ValueError):
        logger.error(
            "Onyx MCP Server: Failed to fetch indexed sources",
            exc_info=True,
        )
        raise
    except Exception as exc:
        logger.error(
            "Onyx MCP Server: Unexpected error fetching indexed sources",
            exc_info=True,
        )
        raise RuntimeError(f"Failed to fetch indexed sources: {exc}") from exc


def lacks_permission(response: httpx.Response) -> bool:
    """A 403 for the token's scope, not for another reason such as a feature
    that is off."""
    if response.status_code != OnyxErrorCode.INSUFFICIENT_PERMISSIONS.status_code:
        return False
    try:
        code = response.json().get("error_code")
    except ValueError:
        return False
    return OnyxErrorCode.for_code(code) is OnyxErrorCode.INSUFFICIENT_PERMISSIONS


async def _fetch_entries(
    access_token: AccessToken,
    route: str,
    adapter: TypeAdapter[list[EntryT]],
    label: str,
    params: dict[str, str] | None = None,
) -> list[EntryT]:
    headers = {"Authorization": f"Bearer {access_token.token}"}
    try:
        response = await get_http_client().get(
            api_url(route), params=params, headers=headers
        )
        response.raise_for_status()
        return adapter.validate_json(response.content)
    except (httpx.HTTPStatusError, httpx.RequestError, ValueError):
        logger.error("Onyx MCP Server: Failed to fetch %s", label, exc_info=True)
        raise
    except Exception as exc:
        logger.error(
            "Onyx MCP Server: Unexpected error fetching %s", label, exc_info=True
        )
        raise RuntimeError(f"Failed to fetch {label}: {exc}") from exc


_DOCUMENT_SET_ENTRIES_ADAPTER = TypeAdapter(list[DocumentSetEntry])
_AGENT_ENTRIES_ADAPTER = TypeAdapter(list[AgentEntry])
_SKILL_ENTRIES_ADAPTER = TypeAdapter(list[SkillEntry])
_CHAT_SKILL_ENTRIES_ADAPTER = TypeAdapter(list[ChatSkillEntry])


async def get_accessible_document_sets(
    access_token: AccessToken,
) -> list[DocumentSetEntry]:
    """Fetch document sets accessible to the current user."""
    return await _fetch_entries(
        access_token,
        "/manage/document-set",
        _DOCUMENT_SET_ENTRIES_ADAPTER,
        "document sets",
        params={"searchable_only": "true"},
    )


async def get_accessible_agents(
    access_token: AccessToken,
) -> list[AgentEntry]:
    """Fetch the agents (personas) the current user can search with."""
    return await _fetch_entries(
        access_token, "/persona", _AGENT_ENTRIES_ADAPTER, "agents"
    )


async def get_accessible_skills(
    access_token: AccessToken,
) -> list[SkillEntry]:
    """Fetch the chat skills the current user can run, as the chat `/` picker
    lists them."""
    return await _fetch_entries(
        access_token,
        "/plugins/chat-skills",
        _SKILL_ENTRIES_ADAPTER,
        "skills",
    )


async def get_chat_skills(access_token: AccessToken) -> list[ChatSkillEntry]:
    """Empty for a token without `read:chat`."""
    response = await get_http_client().get(
        api_url("/plugins/chat-skills"),
        headers={"Authorization": f"Bearer {access_token.token}"},
    )
    if lacks_permission(response):
        return []
    response.raise_for_status()
    return _CHAT_SKILL_ENTRIES_ADAPTER.validate_json(response.content)


async def get_chat_skill_files(
    access_token: AccessToken, name: str, path: str | None = None
) -> tuple[UUID, dict[str, bytes]]:
    """The version of the user's custom skill `name` and its files, by their
    path in the skill. `path` asks for that one file."""
    params = {"name": name} if path is None else {"name": name, "path": path}
    response = await get_http_client().get(
        api_url("/plugins/chat-skills/files"),
        params=params,
        headers={"Authorization": f"Bearer {access_token.token}"},
    )
    response.raise_for_status()
    payload = _ChatSkillFiles.model_validate_json(response.content)
    return payload.version_id, {
        path: b64decode(content) for path, content in payload.files.items()
    }
