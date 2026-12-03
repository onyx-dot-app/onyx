"""Resource template exposing the text of one indexed document."""

from __future__ import annotations

import httpx
from fastmcp.exceptions import ResourceError
from fastmcp.resources import ResourceContent
from mcp.shared.exceptions import McpError
from mcp.types import ErrorData

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.mcp_server.api import mcp_server
from onyx.mcp_server.utils import (
    DOCUMENT_URI_PREFIX,
    api_url,
    get_http_client,
    require_access_token,
)
from onyx.server.documents.models import (
    DOCUMENT_CONTENT_DEFAULT_MAX_CHARS,
    DocumentContent,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()

# The MCP error code for an unknown resource.
_RESOURCE_NOT_FOUND = -32002


def _is_document_not_found(response: httpx.Response) -> bool:
    if response.status_code != OnyxErrorCode.NOT_FOUND.status_code:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    return (
        isinstance(body, dict)
        and body.get("error_code") == OnyxErrorCode.NOT_FOUND.code
    )


@mcp_server.resource(
    DOCUMENT_URI_PREFIX + "{document_id}",
    name="document",
    description=(
        "The indexed text of one document the user can search, as JSON with "
        "`title`, `link`, `source_type`, `updated_at`, `metadata`, `content` and "
        "`truncated`. Take the URI from the `uri` field of a "
        "`search_indexed_documents` result. `document_id` is percent-encoded. "
        f"Long documents are cut to {DOCUMENT_CONTENT_DEFAULT_MAX_CHARS:,} "
        "characters and set `truncated`."
    ),
    mime_type="application/json",
)
async def document_resource(document_id: str) -> list[ResourceContent]:
    """Return one document's text, read with the caller's document permissions."""
    access_token = require_access_token()
    try:
        response = await get_http_client().get(
            api_url("/document/content"),
            params={"document_id": document_id},
            headers={"Authorization": f"Bearer {access_token.token}"},
        )
    except httpx.RequestError as error:
        logger.error("Onyx MCP Server: document read failed: %s", error)
        raise ResourceError("Onyx is unavailable. Retry later.") from error

    # NOT_FOUND also covers documents the user cannot access, so their
    # existence does not leak. The error code tells it from an unknown route.
    if _is_document_not_found(response):
        raise McpError(
            ErrorData(
                code=_RESOURCE_NOT_FOUND,
                message=f"Document not found: {document_id}",
            )
        )
    if not response.is_success:
        logger.error("Onyx MCP Server: document read returned %s", response.status_code)
        raise ResourceError(f"Document read failed with status {response.status_code}")
    document = DocumentContent.model_validate_json(response.content)
    # A template read drops the decorator's mime_type, so set it here.
    return [ResourceContent(document.model_dump_json(), mime_type="application/json")]
