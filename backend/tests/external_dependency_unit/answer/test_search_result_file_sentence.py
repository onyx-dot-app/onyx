"""The file sentence of internal search results in a chat without a sandbox.
Such a chat copies no file, so its results name none."""

import json
from collections.abc import Iterator
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.chat.models import AnswerStreamPart
from onyx.configs.constants import DocumentSource, FileOrigin
from onyx.file_store.file_store import get_default_file_store
from onyx.llm.model_response import Delta
from onyx.server.query_and_chat.streaming_models import (
    AgentResponseStart,
    Packet,
    SearchToolDocumentsDelta,
)
from onyx.tools.models import SearchResult, SearchResults
from onyx.tools.tool_implementations.search.search_tool import SearchTool
from tests.external_dependency_unit.answer.stream_test_utils import (
    create_chat_session,
    final_answer,
)
from tests.external_dependency_unit.code_mode_helpers import (
    ChatLLM,
    last_tool_text,
    send,
    tool_step,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.mock_search_pipeline import (
    MockInternalSearchResult,
    use_mock_search_pipeline,
)

pytestmark = pytest.mark.usefixtures(
    "full_deployment_setup", "mock_external_deps", "default_llm_provider"
)

TITLE = "Q2 revenue.csv"
EXCERPT = "region,revenue"
# The next chunk of the document: a result without the sentence shows both.
REST = "west,10"


@pytest.fixture
def stored_files() -> Iterator[list[str]]:
    file_ids: list[str] = []
    yield file_ids
    for file_id in file_ids:
        get_default_file_store().delete_file(file_id, error_on_missing=False)


def _stored_file(stored_files: list[str], origin: FileOrigin | None) -> str:
    """A connector file with `origin`; None: an ID the file store lacks."""
    if origin is None:
        return f"missing-{uuid4().hex}"
    file_id = get_default_file_store().save_file(
        content=BytesIO(b"region,revenue\nwest,10\n"),
        display_name=TITLE,
        file_origin=origin,
        file_type="text/csv",
    )
    stored_files.append(file_id)
    return file_id


def _chat_searches(
    db_session: Session,
    make_test_user: MakeTestUser,
    searches: list[list[MockInternalSearchResult]],
) -> tuple[list[SearchResult], list[AnswerStreamPart]]:
    """Run one search step for each entry of `searches` in a new chat; the
    results that the model gets, in order, and the streamed parts."""
    user = make_test_user("search_file_sentence")
    session = create_chat_session(db_session, user)
    llm = ChatLLM(
        [
            *(
                tool_step(SearchTool.NAME, f"found-{index}", {"queries": [f"q{index}"]})
                for index in range(len(searches))
            ),
            Delta(content="Revenue grew."),
        ]
    )
    with (
        use_mock_search_pipeline([DocumentSource.GOOGLE_DRIVE]) as internal,
        # The mocked pipeline has no Document rows; keep the chunk's file.
        patch(
            "onyx.tools.tool_implementations.search.search_tool.populate_file_ids_on_sections"
        ),
    ):
        for index, results in enumerate(searches):
            internal.add_search_results(f"q{index}", results)
        parts = send(
            session.id, user, llm, "How did Q2 revenue change?", code_mode=False
        )
    assert final_answer(parts) == "Revenue grew."
    results = [
        result
        for index in range(len(searches))
        for result in SearchResults.model_validate(
            json.loads(last_tool_text(llm, f"found-{index}"))
        ).results
    ]
    return results, parts


def _search_result(
    db_session: Session,
    make_test_user: MakeTestUser,
    stored_files: list[str],
    *,
    origin: FileOrigin | None,
) -> tuple[str, SearchResult]:
    """Search in a new chat for a document whose file has `origin` (None: the
    file store has no such file); the file's ID and the result the model
    gets. The streamed documents keep the file's ID."""
    file_id = _stored_file(stored_files, origin)
    [result], parts = _chat_searches(
        db_session,
        make_test_user,
        [
            [
                MockInternalSearchResult(
                    document_id="q2",
                    source_type=DocumentSource.GOOGLE_DRIVE,
                    semantic_identifier=TITLE,
                    chunk_ind=index,
                    content=content,
                    file_id=file_id,
                )
                for index, content in enumerate((EXCERPT, REST))
            ]
        ],
    )
    # The search's documents and the answer's documents.
    streamed = [
        document.file_id
        for part in parts
        if isinstance(part, Packet)
        for document in (
            part.obj.documents
            if isinstance(part.obj, SearchToolDocumentsDelta)
            else part.obj.final_documents or []
            if isinstance(part.obj, AgentResponseStart)
            else []
        )
    ]
    assert streamed and set(streamed) == {file_id}
    return file_id, result


def test_a_chat_without_a_sandbox_names_no_file(
    db_session: Session,
    make_test_user: MakeTestUser,
    stored_files: list[str],
) -> None:
    _, result = _search_result(
        db_session,
        make_test_user,
        stored_files,
        origin=FileOrigin.CONNECTOR,
    )
    assert result.file_name is None
    assert result.content == f"{EXCERPT}\n{REST}"
