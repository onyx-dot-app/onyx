"""Integration tests for the `document` resource template of the Onyx MCP server."""

from __future__ import annotations

import json
import os
from typing import Any
from uuid import uuid4

import pytest
from mcp import ClientSession
from mcp.shared.exceptions import McpError
from mcp.types import TextResourceContents
from pydantic import AnyUrl

from onyx.db.enums import AccessType
from onyx.mcp_server.utils import DOCUMENT_URI_PREFIX, document_uri
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.document_index import DocumentIndexClient
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.api_key import APIKeyManager
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.document import DocumentManager
from tests.integration.common_utils.managers.llm_provider import LLMProviderManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.managers.user_group import UserGroupManager
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.mcp.test_mcp_server_search import (
    MCP_SEARCH_TOOL,
    auth_headers,
    run_with_mcp_session,
)

DOCUMENT_TEMPLATE = DOCUMENT_URI_PREFIX + "{document_id}"
RESOURCE_NOT_FOUND = -32002


def _read_document(headers: dict[str, str], uri: str) -> dict[str, Any]:
    async def _action(session: ClientSession) -> dict[str, Any]:
        await session.initialize()
        result = await session.read_resource(AnyUrl(uri))
        (contents,) = result.contents
        assert isinstance(contents, TextResourceContents)
        assert contents.mimeType == "application/json"
        return json.loads(contents.text)

    return run_with_mcp_session(headers, _action)


def _read_error_code(headers: dict[str, str], uri: str) -> int:
    async def _action(session: ClientSession) -> int:
        await session.initialize()
        with pytest.raises(McpError) as error:
            await session.read_resource(AnyUrl(uri))
        return error.value.error.code

    return run_with_mcp_session(headers, _action)


def test_search_result_uri_reads_the_whole_document(
    admin_user: DATestUser, document_index_client: DocumentIndexClient
) -> None:
    # The search API needs a default LLM even when it calls none.
    LLMProviderManager.create(user_performing_action=admin_user)
    api_key = APIKeyManager.create(user_performing_action=admin_user)
    cc_pair = CCPairManager.create_from_scratch(user_performing_action=admin_user)
    # Ids hold "/", "?", "#" and "%" (the Ingestion API stores this one
    # percent-encoded), so the URI must encode them.
    content = f"MCP document resource round trip {uuid4().hex}"
    DocumentManager.seed_doc_with_content(
        cc_pair,
        content,
        api_key,
        document_id="https://wiki.example.com/space/Page One?id=7#top",
    )
    document_index_client.refresh()
    headers = auth_headers(admin_user, "mcp-document-resource")

    async def _discover(session: ClientSession) -> Any:
        init = await session.initialize()
        templates = await session.list_resource_templates()
        resources = await session.list_resources()
        search = await session.call_tool(
            MCP_SEARCH_TOOL, {"query": content, "retrieval_only": True}
        )
        return init, templates, resources, search

    init, templates, resources, search = run_with_mcp_session(headers, _discover)

    (template,) = [
        entry
        for entry in templates.resourceTemplates
        if entry.uriTemplate == DOCUMENT_TEMPLATE
    ]
    assert template.mimeType == "application/json"
    # The metadata resources stay as they were.
    assert {str(entry.uri) for entry in resources.resources} >= {
        "resource://indexed_sources",
        "resource://document_sets",
        "resource://agents",
    }
    # Only implemented features are advertised.
    assert init.capabilities.completions is None
    assert init.capabilities.resources is not None
    assert not init.capabilities.resources.subscribe

    assert not search.isError, search
    results = json.loads(search.content[0].text)["results"]
    (hit,) = [result for result in results if content in result["content"]]

    document = _read_document(headers, hit["uri"])
    assert hit["uri"] == document_uri(document["document_id"])
    assert "/" not in hit["uri"].removeprefix(DOCUMENT_URI_PREFIX)
    assert document["content"] == content
    assert document["truncated"] is False
    assert document["title"] == hit["title"]
    assert document["link"] == hit["url"]


def test_unknown_document_is_resource_not_found(admin_user: DATestUser) -> None:
    headers = auth_headers(admin_user, "mcp-document-missing")
    assert (
        _read_error_code(headers, document_uri("no-such-document"))
        == RESOURCE_NOT_FOUND
    )


def test_long_document_is_cut_to_the_size_limit(
    admin_user: DATestUser, document_index_client: DocumentIndexClient
) -> None:
    api_key = APIKeyManager.create(user_performing_action=admin_user)
    cc_pair = CCPairManager.create_from_scratch(user_performing_action=admin_user)
    document = DocumentManager.seed_doc_with_content(
        cc_pair, "lengthy " * 15_000, api_key
    )
    document_index_client.refresh()
    headers = auth_headers(admin_user, "mcp-document-long")

    payload = _read_document(headers, document_uri(document.id))
    assert payload["truncated"] is True
    assert len(payload["content"]) == 100_000

    # API callers can ask for a smaller cut.
    response = client.get(
        f"{API_SERVER_URL}/document/content",
        params={"document_id": document.id, "max_chars": 10},
        headers=headers,
    )
    response.raise_for_status()
    assert response.json()["content"] == "lengthy le"
    assert response.json()["truncated"] is True


@pytest.mark.skipif(
    os.environ.get("RUN_EE_TESTS", "").lower() != "true",
    reason="User group permissions are Enterprise-only",
)
def test_document_resource_respects_acl(
    admin_user: DATestUser, document_index_client: DocumentIndexClient
) -> None:
    member = UserManager.create(name=f"mcp-doc-acl-member-{uuid4().hex[:8]}")
    outsider = UserManager.create(name=f"mcp-doc-acl-outsider-{uuid4().hex[:8]}")
    api_key = APIKeyManager.create(user_performing_action=admin_user)
    group = UserGroupManager.create(
        user_ids=[member.id], user_performing_action=admin_user
    )
    private_cc_pair = CCPairManager.create_from_scratch(
        access_type=AccessType.PRIVATE,
        data_access=[group.id],
        user_performing_action=admin_user,
    )
    UserGroupManager.wait_for_sync(
        user_performing_action=admin_user, user_groups_to_check=[group]
    )
    document = DocumentManager.seed_doc_with_content(
        private_cc_pair, "MCP private document resource text", api_key
    )
    document_index_client.refresh()
    uri = document_uri(document.id)
    member_headers = auth_headers(member, "mcp-doc-acl-member")
    outsider_headers = auth_headers(outsider, "mcp-doc-acl-outsider")

    assert _read_document(member_headers, uri)["content"] == document.content
    # Read right after the member, so a shared cache would leak the document.
    assert _read_error_code(outsider_headers, uri) == RESOURCE_NOT_FOUND
    response = client.get(
        f"{API_SERVER_URL}/document/content",
        params={"document_id": document.id},
        headers=outsider_headers,
    )
    assert response.status_code == 404
