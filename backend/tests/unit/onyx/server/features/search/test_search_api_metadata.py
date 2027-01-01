"""POST /api/search returns each document's metadata as an object."""

import asyncio
import json
from unittest.mock import MagicMock, patch

from onyx.configs.constants import DocumentSource
from onyx.context.search.models import SearchDoc, SearchDocsResponse
from onyx.db.models import User
from onyx.llm.models import ToolResult
from onyx.server.features.search.api import search
from onyx.server.features.search.models import SearchRequest
from onyx.tools.constants import SEARCH_TOOL_ID

_API = "onyx.server.features.search.api"


def _entry(metadata: str | None) -> dict[str, object]:
    return {
        "document": 1,
        "title": "PROJ-1",
        "source_type": "jira",
        "content": "Fix search",
        **({"metadata": metadata} if metadata is not None else {}),
    }


def test_search_returns_document_metadata() -> None:
    metadata = {"reporter": "Ada", "labels": ["mcp", "search"]}
    llm_facing = json.dumps({"results": [_entry(json.dumps(metadata)), _entry(None)]})
    tool = MagicMock(id=7, in_code_tool_id=SEARCH_TOOL_ID)
    search_tool_cls = MagicMock(NAME="internal_search")
    search_tool_cls.return_value.search.return_value = ToolResult(content=llm_facing)

    with (
        patch(f"{_API}.get_session_with_current_tenant"),
        patch(f"{_API}.get_default_llm"),
        patch(f"{_API}.check_llm_cost_limit_for_provider"),
        patch(f"{_API}.check_model_spend_limits"),
        patch(f"{_API}.get_current_search_settings"),
        patch(f"{_API}.get_default_document_index"),
        patch(f"{_API}.load_settings"),
        patch(f"{_API}.get_tools", return_value=[tool]),
        patch(f"{_API}.SearchTool", search_tool_cls),
    ):
        response = asyncio.run(
            search(
                request=SearchRequest(query="who reported PROJ-1"),
                user=MagicMock(spec=User),
            )
        )

    with_metadata, without = response.results
    assert with_metadata.metadata == metadata
    assert without.metadata is None


def _search_doc(document_id: str, is_federated: bool) -> SearchDoc:
    return SearchDoc(
        document_id=document_id,
        chunk_ind=0,
        semantic_identifier=document_id,
        blurb="",
        source_type=DocumentSource.SLACK,
        boost=0,
        hidden=False,
        metadata={},
        match_highlights=[],
        is_federated=is_federated,
    )


def test_search_gives_no_document_id_to_federated_results() -> None:
    llm_facing = json.dumps(
        {"results": [_entry(None), {**_entry(None), "document": 2}]}
    )
    details = SearchDocsResponse(
        search_docs=[
            _search_doc("indexed-doc", is_federated=False),
            _search_doc("C123_1700000000.1", is_federated=True),
        ],
        citation_mapping={1: "indexed-doc", 2: "C123_1700000000.1"},
    )
    tool = MagicMock(id=7, in_code_tool_id=SEARCH_TOOL_ID)
    search_tool_cls = MagicMock(NAME="internal_search")
    search_tool_cls.return_value.search.return_value = ToolResult(
        content=llm_facing, details=details
    )

    with (
        patch(f"{_API}.get_session_with_current_tenant"),
        patch(f"{_API}.get_default_llm"),
        patch(f"{_API}.check_llm_cost_limit_for_provider"),
        patch(f"{_API}.check_model_spend_limits"),
        patch(f"{_API}.get_current_search_settings"),
        patch(f"{_API}.get_default_document_index"),
        patch(f"{_API}.load_settings"),
        patch(f"{_API}.get_tools", return_value=[tool]),
        patch(f"{_API}.SearchTool", search_tool_cls),
    ):
        response = asyncio.run(
            search(
                request=SearchRequest(query="launch plan"),
                user=MagicMock(spec=User),
            )
        )

    indexed, federated = response.results
    assert indexed.document_id == "indexed-doc"
    # A live Slack hit is not in the index, so its id cannot be read.
    assert federated.document_id is None
