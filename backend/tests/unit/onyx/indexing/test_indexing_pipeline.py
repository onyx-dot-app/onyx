import random
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext
from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace
from typing import Any, List, cast
from unittest.mock import MagicMock, Mock, patch

import pytest

from onyx.access.models import ExternalAccess
from onyx.connectors.cross_connector_utils.tabular_section_utils import (
    CONTENT_SKIPPED_PLACEHOLDER,
    tabular_file_to_sections,
)
from onyx.connectors.models import (
    ConnectorFailure,
    Document,
    DocumentFailure,
    DocumentSource,
    ImageSection,
    IndexAttemptMetadata,
    TabularSection,
    TextSection,
)
from onyx.db.enums import IndexModelStatus
from onyx.document_index.chunk_content_enrichment import (
    generate_enriched_content_for_chunk_embedding,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.hooks.executor import HookSkipped, HookSoftFailed
from onyx.hooks.points.document_ingestion import (
    DocumentIngestionResponse,
    DocumentIngestionSection,
)
from onyx.indexing.adapters.document_indexing_adapter import (
    DocumentIndexingBatchAdapter,
)
from onyx.indexing.chunker import Chunker
from onyx.indexing.embedder import DefaultIndexingEmbedder
from onyx.indexing.indexing_pipeline import (
    INDEXING_PIPELINE_TRACE_NAME,
    DocumentBatchPrepareContext,
    DocumentPushFailure,
    IndexingPipelineResult,
    _apply_document_ingestion_hook,
    _partition_documents_blocked_by_llm_spend_limit,
    _system_llm_enrichment_is_allowed,
    add_contextual_summaries,
    filter_documents,
    get_docs_to_update,
    index_doc_batch,
    index_doc_batch_with_handler,
    process_image_sections,
    run_indexing_pipeline,
)
from onyx.indexing.models import DocAwareChunk
from onyx.llm.constants import LlmProviderNames
from onyx.llm.model_capabilities import get_max_input_tokens
from onyx.llm.models import AssistantMessage, TextContent
from onyx.tracing.flows import LLMFlow
from onyx.tracing.framework.create import ensure_trace, get_current_trace
from onyx.tracing.framework.traces import TraceContentMode


def create_test_document(
    doc_id: str = "test_id",
    title: str | None = "Test Title",
    semantic_id: str = "test_semantic_id",
    sections: List[TextSection] | None = None,
) -> Document:
    if sections is None:
        sections = [TextSection(text="Test content", link="test_link")]
    return Document(
        id=doc_id,
        title=title,
        semantic_identifier=semantic_id,
        sections=cast(list[TextSection | ImageSection], sections),
        source=DocumentSource.FILE,
        metadata={},
    )


def test_filter_documents_empty_title_and_content() -> None:
    doc = create_test_document(
        title="", semantic_id="", sections=[TextSection(text="", link="test_link")]
    )
    docs, failures = filter_documents([doc])
    assert len(docs) == 0
    assert len(failures) == 0


def test_filter_documents_empty_title_with_content() -> None:
    doc = create_test_document(
        title="", sections=[TextSection(text="Valid content", link="test_link")]
    )
    docs, failures = filter_documents([doc])
    assert len(docs) == 1
    assert docs[0].id == "test_id"
    assert len(failures) == 0


def test_filter_documents_empty_content_with_title() -> None:
    doc = create_test_document(
        title="Valid Title", sections=[TextSection(text="", link="test_link")]
    )
    docs, failures = filter_documents([doc])
    assert len(docs) == 1
    assert docs[0].id == "test_id"
    assert len(failures) == 0


def test_filter_documents_exceeding_max_chars() -> None:
    limit = 100
    long_text = "a" * (limit + 1)
    doc = create_test_document(sections=[TextSection(text=long_text, link="test_link")])
    with patch("onyx.indexing.indexing_pipeline.MAX_DOCUMENT_CHARS", limit):
        docs, failures = filter_documents([doc])
    assert len(docs) == 0
    assert len(failures) == 1
    assert failures[0].failed_document is not None
    assert failures[0].failed_document.document_id == "test_id"
    assert "too large to index" in failures[0].failure_message
    assert "MAX_DOCUMENT_CHARS" in failures[0].failure_message


def test_filter_documents_valid_document() -> None:
    doc = create_test_document(
        title="Valid Title",
        sections=[TextSection(text="Valid content", link="test_link")],
    )
    docs, failures = filter_documents([doc])
    assert len(docs) == 1
    assert docs[0].id == "test_id"
    assert docs[0].title == "Valid Title"
    assert len(failures) == 0


def test_filter_documents_whitespace_only() -> None:
    doc = create_test_document(
        title="   ",
        semantic_id="  ",
        sections=[TextSection(text="   ", link="test_link")],
    )
    docs, failures = filter_documents([doc])
    assert len(docs) == 0
    assert len(failures) == 0


def test_filter_documents_semantic_id_no_title() -> None:
    doc = create_test_document(
        title=None,
        semantic_id="Valid Semantic ID",
        sections=[TextSection(text="Valid content", link="test_link")],
    )
    docs, failures = filter_documents([doc])
    assert len(docs) == 1
    assert docs[0].semantic_identifier == "Valid Semantic ID"
    assert len(failures) == 0


def test_filter_documents_multiple_sections() -> None:
    doc = create_test_document(
        sections=[
            TextSection(text="Content 1", link="test_link"),
            TextSection(text="Content 2", link="test_link"),
            TextSection(text="Content 3", link="test_link"),
        ]
    )
    docs, failures = filter_documents([doc])
    assert len(docs) == 1
    assert len(docs[0].sections) == 3
    assert len(failures) == 0


def test_filter_documents_multiple_documents() -> None:
    docs_input = [
        create_test_document(doc_id="1", title="Title 1"),
        create_test_document(
            doc_id="2", title="", sections=[TextSection(text="", link="test_link")]
        ),  # Should be filtered (empty, no failure)
        create_test_document(doc_id="3", title="Title 3"),
    ]
    docs, failures = filter_documents(docs_input)
    assert len(docs) == 2
    assert {doc.id for doc in docs} == {"1", "3"}
    assert len(failures) == 0


def test_filter_documents_empty_batch() -> None:
    docs, failures = filter_documents([])
    assert len(docs) == 0
    assert len(failures) == 0


@pytest.mark.parametrize(
    "document_ids, expected_indices",
    [
        pytest.param(("a", "b", "a"), (0, 1), id="non-contiguous-duplicate"),
        pytest.param(("a", "a", "b"), (0, 2), id="contiguous-duplicate"),
        pytest.param(("a", "b"), (0, 1), id="unique-documents"),
    ],
)
def test_index_batch_prepares_each_document_once(
    document_ids: tuple[str, ...], expected_indices: tuple[int, ...]
) -> None:
    documents = [
        create_test_document(doc_id=doc_id, title=f"Occurrence {index}")
        for index, doc_id in enumerate(document_ids)
    ]
    adapter = MagicMock(spec=DocumentIndexingBatchAdapter)
    adapter.connector_id = 1
    adapter.credential_id = 2
    adapter.index_attempt_metadata = None
    adapter.prepare.return_value = None

    with (
        patch(f"{_PATCH_PREFIX}.execute_hook", return_value=HookSkipped()),
        patch(f"{_PATCH_PREFIX}.get_session_with_current_tenant"),
    ):
        index_doc_batch(
            document_batch=documents,
            chunker=MagicMock(),
            embedder=MagicMock(),
            document_index=MagicMock(),
            request_id=None,
            tenant_id="tenant",
            adapter=adapter,
            written_search_settings_id=1,
        )

    adapter.prepare.assert_called_once()
    assert adapter.prepare.call_args.args[0] == [
        documents[index] for index in expected_indices
    ]


@patch("onyx.llm.model_capabilities.GEN_AI_MAX_TOKENS", 4096)
@pytest.mark.parametrize("enable_contextual_rag", [True, False])
def test_contextual_rag(
    embedder: DefaultIndexingEmbedder, enable_contextual_rag: bool
) -> None:
    short_section_1 = "This is a short section."
    long_section = (
        "This is a long section that should be split into multiple chunks. " * 100
    )
    short_section_2 = "This is another short section."
    short_section_3 = "This is another short section again."
    short_section_4 = "Final short section."
    semantic_identifier = "Test Document"

    document = Document(
        id="test_doc",
        source=DocumentSource.WEB,
        semantic_identifier=semantic_identifier,
        metadata={"tags": ["tag1", "tag2"]},
        doc_updated_at=None,
        sections=[
            TextSection(text=short_section_1, link="link1"),
            TextSection(text=short_section_2, link="link2"),
            TextSection(text=long_section, link="link3"),
            TextSection(text=short_section_3, link="link4"),
            TextSection(text=short_section_4, link="link5"),
        ],
    )
    indexing_documents = process_image_sections([document])

    mock_llm_invoke_count = 0
    counter_lock = threading.Lock()

    def mock_llm_invoke(
        *args: Any,  # noqa: ARG001
        **kwargs: Any,  # noqa: ARG001
    ) -> AssistantMessage:
        nonlocal mock_llm_invoke_count
        with counter_lock:
            mock_llm_invoke_count += 1
        return AssistantMessage(
            content=[TextContent(text=f"Test{mock_llm_invoke_count}")]
        )

    llm_tokenizer = embedder.embedding_model.tokenizer

    mock_llm = Mock()
    mock_llm.config.max_input_tokens = get_max_input_tokens(
        model_provider=LlmProviderNames.OPENAI, model_name="gpt-6-sol"
    )
    mock_llm.invoke = mock_llm_invoke

    chunker = Chunker(
        tokenizer=embedder.embedding_model.tokenizer,
        enable_multipass=False,
        enable_contextual_rag=enable_contextual_rag,
    )
    chunks = chunker.chunk(indexing_documents)

    chunks = add_contextual_summaries(
        chunks=chunks,
        llm=mock_llm,
        tokenizer=llm_tokenizer,
        chunk_token_limit=chunker.chunk_token_limit * 2,
    )

    assert len(chunks) == 5
    assert short_section_1 in chunks[0].content
    assert short_section_3 in chunks[-1].content
    assert short_section_4 in chunks[-1].content
    assert "tag1" in chunks[0].metadata_suffix_keyword
    assert "tag2" in chunks[0].metadata_suffix_semantic

    # The doc summary is computed once (the first LLM call) and shared by every
    # chunk. The per-chunk context calls then run in parallel
    # (run_functions_tuples_in_parallel), so the mock's "TestN" counter is assigned
    # to chunks in nondeterministic order — assert the SET of contexts rather than a
    # per-chunk ordering.
    if enable_contextual_rag:
        assert all(chunk.doc_summary == "Test1" for chunk in chunks)
        assert {chunk.chunk_context for chunk in chunks} == {
            f"Test{n}" for n in range(2, 2 + len(chunks))
        }
    else:
        assert all(chunk.doc_summary == "" for chunk in chunks)
        assert all(chunk.chunk_context == "" for chunk in chunks)


def _contextual_chunks(
    embedder: DefaultIndexingEmbedder,
    llm_invoke: Callable[..., AssistantMessage],
    text: str,
) -> list[DocAwareChunk]:
    """Chunks of one document after contextual RAG ran with the given LLM."""
    document = Document(
        id="test_doc",
        source=DocumentSource.WEB,
        semantic_identifier="Test Document",
        metadata={},
        doc_updated_at=None,
        sections=[TextSection(text=text, link="link")],
    )
    tokenizer = embedder.embedding_model.tokenizer
    llm = Mock()
    llm.config.max_input_tokens = get_max_input_tokens(
        model_provider=LlmProviderNames.OPENAI, model_name="gpt-6-sol"
    )
    llm.invoke = llm_invoke
    chunker = Chunker(
        tokenizer=tokenizer, enable_multipass=False, enable_contextual_rag=True
    )
    return add_contextual_summaries(
        chunks=chunker.chunk(process_image_sections([document])),
        llm=llm,
        tokenizer=tokenizer,
        chunk_token_limit=chunker.chunk_token_limit * 2,
    )


def _invoke_failing_for(flow: LLMFlow) -> Callable[..., AssistantMessage]:
    def invoke(*_args: Any, **kwargs: Any) -> AssistantMessage:
        if kwargs["context"].flow == flow:
            raise RuntimeError(f"{flow.value} call failed")
        return AssistantMessage(content=[TextContent(text="llm text")])

    return invoke


@pytest.mark.parametrize(
    "flow", [LLMFlow.CONTEXTUAL_RAG_DOC_SUMMARY, LLMFlow.CONTEXTUAL_RAG_CHUNK_CONTEXT]
)
@patch("onyx.llm.model_capabilities.GEN_AI_MAX_TOKENS", 4096)
def test_contextual_rag_raises_when_a_call_fails(
    embedder: DefaultIndexingEmbedder, flow: LLMFlow
) -> None:
    """A failed summary or chunk-context call fails the document instead of
    indexing it without context, so the batch handler reports it per document."""
    with pytest.raises(RuntimeError, match="call failed"):
        _contextual_chunks(
            embedder,
            _invoke_failing_for(flow),
            "A sentence to fill the document. " * 2000,
        )


def _failed_ids(result: IndexingPipelineResult) -> list[str]:
    ids: list[str] = []
    for failure in result.failures:
        assert failure.failed_document is not None
        ids.append(failure.failed_document.document_id)
    return ids


def _index_batch_with_handler(
    index_doc_batch_mock: Any,
    doc_ids: list[str],
    on_indexable_batch: Callable[[], None] | None = None,
) -> IndexingPipelineResult:
    documents = [_make_doc(doc_id) for doc_id in doc_ids]
    with (
        patch(f"{_PATCH_PREFIX}.index_doc_batch", index_doc_batch_mock),
        patch(f"{_PATCH_PREFIX}.sentry_sdk"),
    ):
        return index_doc_batch_with_handler(
            written_search_settings_id=1,
            chunker=MagicMock(),
            embedder=MagicMock(),
            document_index=MagicMock(),
            document_batch=documents,
            request_id=None,
            tenant_id="tenant",
            adapter=MagicMock(),
            on_indexable_batch=on_indexable_batch,
        )


def _raise_for_bad_doc(**kwargs: Any) -> IndexingPipelineResult:
    documents = kwargs["document_batch"]
    # "a" is up to date, so prepare() selects only the other two.
    kwargs["on_prepared"]({doc.id for doc in documents if doc.id != "a"})
    if any(doc.id == "bad" for doc in documents):
        raise RuntimeError("cannot index bad")
    return IndexingPipelineResult(
        new_docs=len(documents),
        total_docs=len(documents),
        total_chunks=2 * len(documents),
        failures=[],
    )


def test_trace_start_failure_does_not_retry_committed_work() -> None:
    index = MagicMock(side_effect=_raise_for_bad_doc)
    start_trace = Mock(side_effect=RuntimeError("trace unavailable"))
    result = _index_batch_with_handler(index, ["a", "b"], start_trace)
    assert not result.failures
    index.assert_called_once()


def test_batch_handler_fails_only_the_document_that_raises() -> None:
    index_doc_batch_mock = MagicMock(side_effect=_raise_for_bad_doc)

    start_trace = Mock()
    result = _index_batch_with_handler(
        index_doc_batch_mock, ["a", "bad", "b"], start_trace
    )
    start_trace.assert_called_once_with()

    assert result.new_docs == 2
    assert result.total_docs == 3
    assert result.total_chunks == 4
    assert _failed_ids(result) == ["bad"]
    assert result.failures[0].failure_message == "cannot index bad"
    # The batch once, then each document on its own. Only the documents the
    # batch had prepared skip the change gates, "a" was up to date.
    assert [
        call.kwargs["force_update"] for call in index_doc_batch_mock.call_args_list
    ] == [False, False, True, True]


def test_batch_handler_does_not_retry_a_failed_document_push() -> None:
    """The documents are already written when the push fails, so a retry per
    document would find them unchanged and drop the failure."""
    index_doc_batch_mock = MagicMock(side_effect=DocumentPushFailure("sink down"))

    result = _index_batch_with_handler(index_doc_batch_mock, ["a", "b"])

    assert _failed_ids(result) == ["a", "b"]
    assert index_doc_batch_mock.call_count == 1


def test_index_batch_wraps_a_failed_document_push() -> None:
    """A push that raises after the documents are written surfaces as a
    DocumentPushFailure, so the handler does not retry per document."""
    document = _make_doc("doc")
    adapter = MagicMock()
    adapter.connector_id = 1
    adapter.credential_id = 2
    adapter.index_attempt_metadata = None
    adapter.prepare.return_value = DocumentBatchPrepareContext(
        updatable_docs=[document],
        id_to_boost_map={},
    )
    adapter.lock_context.return_value = _make_ctx()
    adapter.prepare_enrichment.return_value = MagicMock(
        doc_id_to_previous_chunk_cnt={}, doc_id_to_new_chunk_cnt={}
    )
    chunker = MagicMock()
    chunker.chunk.return_value = []
    embedding_result = MagicMock(successful_chunk_ids=[], connector_failures=[])
    chunk_store = MagicMock()
    chunk_store.stream.return_value = iter([])
    embed_ctx = _make_ctx()
    embed_ctx.__enter__ = MagicMock(return_value=(embedding_result, chunk_store))

    with (
        patch(
            f"{_PATCH_PREFIX}._apply_document_ingestion_hook",
            side_effect=lambda documents: documents,
        ),
        patch(f"{_PATCH_PREFIX}.embed_and_stream", return_value=embed_ctx),
        patch(
            f"{_PATCH_PREFIX}.write_chunks_to_vector_db_with_backoff",
            return_value=([MagicMock(document_id="doc", already_existed=False)], []),
        ),
        patch(f"{_PATCH_PREFIX}.update_docs_content_hash__no_commit"),
        patch(f"{_PATCH_PREFIX}.update_docs_source_info__no_commit"),
        patch(
            f"{_PATCH_PREFIX}._maybe_push_documents",
            side_effect=RuntimeError("sink down"),
        ),
        pytest.raises(DocumentPushFailure, match="sink down"),
    ):
        index_doc_batch(
            written_search_settings_id=1,
            document_batch=[document],
            chunker=chunker,
            embedder=MagicMock(),
            document_index=MagicMock(),
            request_id=None,
            tenant_id="tenant",
            adapter=adapter,
        )


@pytest.mark.parametrize(
    "skip_document_row_writes, index_to_secondary",
    [(False, False), (True, False), (False, True)],
)
def test_index_batch_writes_source_info_only_for_documents_the_index_took(
    skip_document_row_writes: bool,
    index_to_secondary: bool,
) -> None:
    """A document whose index write failed keeps its stored type and size, so
    the change gates still see the reported ones as new on the next sync. A
    re-chunk that skips row writes rebuilt its documents without them and
    writes none. A FUTURE write stamps none either, as with the content hash:
    the row is shared, so the PRESENT poll would skip a document whose PRESENT
    write failed."""
    written = _make_doc("written")
    failed = _make_doc("failed")
    for doc in (written, failed):
        doc.source_mime_type = "application/pdf"
        doc.source_size_bytes = 2048
    adapter = MagicMock()
    adapter.connector_id = 1
    adapter.credential_id = 2
    adapter.index_attempt_metadata = None
    adapter.prepare.return_value = DocumentBatchPrepareContext(
        updatable_docs=[written, failed],
        id_to_boost_map={},
    )
    adapter.lock_context.return_value = _make_ctx()
    adapter.prepare_enrichment.return_value = MagicMock(
        doc_id_to_previous_chunk_cnt={}, doc_id_to_new_chunk_cnt={}
    )
    chunker = MagicMock()
    chunker.chunk.return_value = []
    embedding_result = MagicMock(successful_chunk_ids=[], connector_failures=[])
    chunk_store = MagicMock()
    chunk_store.stream.return_value = iter([])
    embed_ctx = _make_ctx()
    embed_ctx.__enter__ = MagicMock(return_value=(embedding_result, chunk_store))

    with (
        patch(
            f"{_PATCH_PREFIX}._apply_document_ingestion_hook",
            side_effect=lambda documents: documents,
        ),
        patch(f"{_PATCH_PREFIX}.embed_and_stream", return_value=embed_ctx),
        patch(
            f"{_PATCH_PREFIX}.write_chunks_to_vector_db_with_backoff",
            return_value=(
                [MagicMock(document_id="written", already_existed=True)],
                [
                    ConnectorFailure(
                        failed_document=DocumentFailure(document_id="failed"),
                        failure_message="write failed",
                    )
                ],
            ),
        ),
        patch(f"{_PATCH_PREFIX}.update_docs_content_hash__no_commit"),
        patch(
            f"{_PATCH_PREFIX}.update_docs_source_info__no_commit"
        ) as update_source_info,
        patch(f"{_PATCH_PREFIX}._maybe_push_documents"),
    ):
        index_doc_batch(
            written_search_settings_id=1,
            document_batch=[written, failed],
            chunker=chunker,
            embedder=MagicMock(),
            document_index=MagicMock(),
            request_id=None,
            tenant_id="tenant",
            adapter=adapter,
            skip_document_row_writes=skip_document_row_writes,
            index_to_secondary=index_to_secondary,
        )

    if skip_document_row_writes or index_to_secondary:
        update_source_info.assert_not_called()
        return
    update_source_info.assert_called_once()
    assert update_source_info.call_args.kwargs["ids_to_source_info"] == {
        "written": ("application/pdf", 2048)
    }


def test_batch_handler_forces_only_the_documents_the_batch_prepared() -> None:
    """Through the real index_doc_batch: prepare() selects one of two documents,
    the batch raises after that, and only the selected document is retried
    with the change gates off."""
    prepared = _make_doc("prepared")
    unchanged = _make_doc("unchanged")
    adapter = MagicMock()
    adapter.connector_id = 1
    adapter.credential_id = 2
    adapter.index_attempt_metadata = None
    # The batch prepares one document. Each retry then finds nothing to do.
    adapter.prepare.side_effect = [
        DocumentBatchPrepareContext(updatable_docs=[prepared], id_to_boost_map={}),
        None,
        None,
    ]
    adapter.lock_context.return_value = _make_ctx()
    chunker = MagicMock()
    chunker.chunk.side_effect = RuntimeError("chunker down")

    with (
        patch(
            f"{_PATCH_PREFIX}._apply_document_ingestion_hook",
            side_effect=lambda documents: documents,
        ),
        patch(f"{_PATCH_PREFIX}.sentry_sdk"),
    ):
        result = index_doc_batch_with_handler(
            written_search_settings_id=1,
            chunker=chunker,
            embedder=MagicMock(),
            document_index=MagicMock(),
            document_batch=[prepared, unchanged],
            request_id=None,
            tenant_id="tenant",
            adapter=adapter,
        )

    assert result.failures == []
    # (documents, ignore_time_skip, index_to_secondary, force_update) per call.
    assert [
        ([doc.id for doc in call.args[0]], call.args[3])
        for call in adapter.prepare.call_args_list
    ] == [
        (["prepared", "unchanged"], False),
        (["prepared"], True),
        (["unchanged"], False),
    ]


def test_batch_handler_does_not_retry_a_single_document_batch() -> None:
    index_doc_batch_mock = MagicMock(side_effect=_raise_for_bad_doc)

    result = _index_batch_with_handler(index_doc_batch_mock, ["bad"])

    assert _failed_ids(result) == ["bad"]
    assert index_doc_batch_mock.call_count == 1


def test_batch_handler_passes_a_clean_batch_through() -> None:
    index_doc_batch_mock = MagicMock(side_effect=_raise_for_bad_doc)

    result = _index_batch_with_handler(index_doc_batch_mock, ["a", "b"])

    assert result.new_docs == 2
    assert result.failures == []
    assert index_doc_batch_mock.call_count == 1


@pytest.mark.parametrize(
    "doc_ids, expected_batches, expected_new_docs",
    [
        pytest.param(
            ["a", "bad", "a"],
            [["a", "bad"], ["a"], ["bad"]],
            1,
            id="non-contiguous-duplicate",
        ),
        pytest.param(["bad", "bad"], [["bad"]], 0, id="one-unique-failed-document"),
    ],
)
def test_batch_handler_retries_each_document_once(
    doc_ids: list[str], expected_batches: list[list[str]], expected_new_docs: int
) -> None:
    index = MagicMock(side_effect=_raise_for_bad_doc)

    result = _index_batch_with_handler(index, doc_ids)

    assert [
        [doc.id for doc in call.kwargs["document_batch"]]
        for call in index.call_args_list
    ] == expected_batches
    assert result.new_docs == expected_new_docs
    assert result.total_docs == len(expected_batches[0])
    assert _failed_ids(result) == ["bad"]


# ---------------------------------------------------------------------------
# _apply_document_ingestion_hook
# ---------------------------------------------------------------------------

_PATCH_EXECUTE_HOOK = "onyx.indexing.indexing_pipeline.execute_hook"
_PATCH_GET_SESSION = "onyx.indexing.indexing_pipeline.get_session_with_current_tenant"


def _make_doc(
    doc_id: str = "doc1",
    sections: list[TextSection | ImageSection] | None = None,
) -> Document:
    if sections is None:
        sections = [TextSection(text="Hello", link="http://example.com")]
    return Document(
        id=doc_id,
        title="Test Doc",
        semantic_identifier="test-doc",
        sections=sections,
        source=DocumentSource.FILE,
        metadata={},
    )


# ---------------------------------------------------------------------------
# _maybe_push_documents
# ---------------------------------------------------------------------------

_PATCH_MULTI_TENANT = "onyx.indexing.indexing_pipeline.MULTI_TENANT"
_PATCH_GET_CC_PAIR = "onyx.indexing.indexing_pipeline.get_connector_credential_pair"
_PATCH_GET_SESSION_AW = (
    "onyx.indexing.indexing_pipeline.get_session_with_current_tenant"
)
_PATCH_EXECUTE_HOOK = "onyx.indexing.indexing_pipeline.execute_hook"


def _make_adapter(connector_id: int = 1, credential_id: int = 1) -> MagicMock:
    adapter = MagicMock()
    adapter.connector_id = connector_id
    adapter.credential_id = credential_id
    return adapter


def _make_cc_pair(is_public: bool) -> MagicMock:
    from onyx.db.enums import AccessType

    cc_pair = MagicMock()
    cc_pair.access_type = AccessType.PUBLIC if is_public else AccessType.PRIVATE
    return cc_pair


def _make_insertion_records(doc_ids: list[str]) -> list[Any]:
    from onyx.document_index.interfaces import DocumentInsertionRecord

    return [
        DocumentInsertionRecord(document_id=d, already_existed=False) for d in doc_ids
    ]


def _make_ctx() -> MagicMock:
    ctx = MagicMock()
    ctx.__enter__ = MagicMock(return_value=MagicMock())
    ctx.__exit__ = MagicMock(return_value=False)
    return ctx


def test_document_push_skipped_when_from_beginning() -> None:
    from onyx.indexing.indexing_pipeline import _maybe_push_documents

    doc = _make_doc(doc_id="doc1")
    with (
        patch(_PATCH_MULTI_TENANT, False),
        patch(_PATCH_EXECUTE_HOOK) as mock_hook,
    ):
        _maybe_push_documents(
            _make_adapter(),
            [doc],
            _make_insertion_records(["doc1"]),
            from_beginning=True,
        )
    mock_hook.assert_not_called()


def test_document_push_skipped_in_multi_tenant_mode() -> None:
    from onyx.indexing.indexing_pipeline import _maybe_push_documents

    doc = _make_doc(doc_id="doc1")
    with (
        patch(_PATCH_MULTI_TENANT, True),
        patch(
            "onyx.indexing.indexing_pipeline.get_document_push_config",
            return_value=None,
        ),
        patch(_PATCH_EXECUTE_HOOK) as mock_hook,
    ):
        _maybe_push_documents(_make_adapter(), [doc], _make_insertion_records(["doc1"]))
    mock_hook.assert_not_called()


def test_document_push_config_sink_skipped_in_multi_tenant_mode() -> None:
    from onyx.indexing.indexing_pipeline import _maybe_push_documents
    from onyx.utils.external_endpoint import ExternalEndpointConfig
    from onyx.utils.url import OutboundSSRFParams

    config = ExternalEndpointConfig(
        endpoint_url="https://push.example.com/docs",
        timeout_seconds=30.0,
        ssrf_policy=OutboundSSRFParams(
            allow_private_network=True,
            block_loopback_and_link_local=False,
            block_link_local_only=False,
        ),
    )
    doc = _make_doc(doc_id="doc1")
    with (
        patch(_PATCH_MULTI_TENANT, True),
        patch(
            "onyx.indexing.indexing_pipeline.get_document_push_config",
            return_value=config,
        ),
        patch(_PATCH_EXECUTE_HOOK) as mock_hook,
        patch(
            "onyx.indexing.indexing_pipeline.push_document_via_config"
        ) as mock_config_push,
    ):
        _maybe_push_documents(_make_adapter(), [doc], _make_insertion_records(["doc1"]))

    # Multi-tenant skips both sinks — even with the env config set.
    mock_config_push.assert_not_called()
    mock_hook.assert_not_called()


def test_document_push_skipped_when_no_insertion_records() -> None:
    from onyx.indexing.indexing_pipeline import _maybe_push_documents

    doc = _make_doc(doc_id="doc1")
    with (
        patch(_PATCH_MULTI_TENANT, False),
        patch(_PATCH_EXECUTE_HOOK) as mock_hook,
    ):
        _maybe_push_documents(_make_adapter(), [doc], [])
    mock_hook.assert_not_called()


def test_document_push_skipped_for_non_public_connector() -> None:
    from onyx.indexing.indexing_pipeline import _maybe_push_documents

    doc = _make_doc(doc_id="doc1")
    with (
        patch(_PATCH_MULTI_TENANT, False),
        patch(_PATCH_GET_SESSION_AW, return_value=_make_ctx()),
        patch(_PATCH_GET_CC_PAIR, return_value=_make_cc_pair(is_public=False)),
        patch(_PATCH_EXECUTE_HOOK) as mock_hook,
    ):
        _maybe_push_documents(_make_adapter(), [doc], _make_insertion_records(["doc1"]))
    mock_hook.assert_not_called()


def test_document_push_fires_execute_hook_for_public_doc() -> None:
    from onyx.db.enums import HookPoint
    from onyx.indexing.document_push import DocumentPushResponse
    from onyx.indexing.indexing_pipeline import _maybe_push_documents

    doc = _make_doc(doc_id="doc1")
    with (
        patch(_PATCH_MULTI_TENANT, False),
        patch(_PATCH_GET_SESSION_AW, return_value=_make_ctx()),
        patch(_PATCH_GET_CC_PAIR, return_value=_make_cc_pair(is_public=True)),
        patch(
            "onyx.indexing.indexing_pipeline.get_document_push_config",
            return_value=None,
        ),
        patch(_PATCH_EXECUTE_HOOK) as mock_hook,
    ):
        _maybe_push_documents(_make_adapter(), [doc], _make_insertion_records(["doc1"]))

    mock_hook.assert_called_once()
    call_kwargs = mock_hook.call_args.kwargs
    assert call_kwargs["hook_point"] == HookPoint.DOCUMENT_PUSH
    assert call_kwargs["response_type"] is DocumentPushResponse
    payload = call_kwargs["payload"]
    assert payload["document_id"] == "doc1"
    assert payload["content"] == "Hello"


def test_document_push_config_wins_and_skips_hook() -> None:
    from onyx.indexing.indexing_pipeline import _maybe_push_documents
    from onyx.utils.external_endpoint import ExternalEndpointConfig
    from onyx.utils.url import OutboundSSRFParams

    config = ExternalEndpointConfig(
        endpoint_url="https://push.example.com/docs",
        timeout_seconds=30.0,
        ssrf_policy=OutboundSSRFParams(
            allow_private_network=True,
            block_loopback_and_link_local=False,
            block_link_local_only=False,
        ),
    )
    doc = _make_doc(doc_id="doc1")
    with (
        patch(_PATCH_MULTI_TENANT, False),
        patch(_PATCH_GET_SESSION_AW, return_value=_make_ctx()),
        patch(_PATCH_GET_CC_PAIR, return_value=_make_cc_pair(is_public=True)),
        patch(
            "onyx.indexing.indexing_pipeline.get_document_push_config",
            return_value=config,
        ),
        patch(_PATCH_EXECUTE_HOOK) as mock_hook,
        patch(
            "onyx.indexing.indexing_pipeline.push_document_via_config"
        ) as mock_config_push,
    ):
        _maybe_push_documents(_make_adapter(), [doc], _make_insertion_records(["doc1"]))

    # Either/or: the config-driven sink wins and the hook DB lookup is skipped.
    mock_config_push.assert_called_once()
    assert mock_config_push.call_args.args[0].document_id == "doc1"
    mock_hook.assert_not_called()


def test_document_push_falls_back_to_hook_when_config_unset() -> None:
    from onyx.indexing.indexing_pipeline import _maybe_push_documents

    doc = _make_doc(doc_id="doc1")
    with (
        patch(_PATCH_MULTI_TENANT, False),
        patch(_PATCH_GET_SESSION_AW, return_value=_make_ctx()),
        patch(_PATCH_GET_CC_PAIR, return_value=_make_cc_pair(is_public=True)),
        patch(
            "onyx.indexing.indexing_pipeline.get_document_push_config",
            return_value=None,
        ),
        patch(_PATCH_EXECUTE_HOOK) as mock_hook,
        patch(
            "onyx.indexing.indexing_pipeline.push_document_via_config"
        ) as mock_config_push,
    ):
        _maybe_push_documents(_make_adapter(), [doc], _make_insertion_records(["doc1"]))

    mock_hook.assert_called_once()
    mock_config_push.assert_not_called()


def test_document_push_hook_exception_propagates() -> None:
    from onyx.indexing.indexing_pipeline import _maybe_push_documents

    doc = _make_doc(doc_id="doc1")
    with (
        patch(_PATCH_MULTI_TENANT, False),
        patch(_PATCH_GET_SESSION_AW, return_value=_make_ctx()),
        patch(_PATCH_GET_CC_PAIR, return_value=_make_cc_pair(is_public=True)),
        patch(
            "onyx.indexing.indexing_pipeline.get_document_push_config",
            return_value=None,
        ),
        patch(_PATCH_EXECUTE_HOOK, side_effect=RuntimeError("hard fail")),
        pytest.raises(RuntimeError, match="hard fail"),
    ):
        # Fail strategy is the executor's responsibility — exceptions must propagate.
        _maybe_push_documents(_make_adapter(), [doc], _make_insertion_records(["doc1"]))


def test_document_ingestion_hook_skipped_passes_through() -> None:
    doc = _make_doc()
    with (
        patch(_PATCH_EXECUTE_HOOK, return_value=HookSkipped()),
        patch(_PATCH_GET_SESSION),
    ):
        result = _apply_document_ingestion_hook([doc])
    assert result == [doc]


def test_document_ingestion_hook_soft_failed_passes_through() -> None:
    doc = _make_doc()
    with (
        patch(_PATCH_EXECUTE_HOOK, return_value=HookSoftFailed()),
        patch(_PATCH_GET_SESSION),
    ):
        result = _apply_document_ingestion_hook([doc])
    assert result == [doc]


def test_document_ingestion_hook_none_sections_drops_document() -> None:
    doc = _make_doc()
    with (
        patch(
            _PATCH_EXECUTE_HOOK,
            return_value=DocumentIngestionResponse(
                sections=None, rejection_reason="PII detected"
            ),
        ),
        patch(_PATCH_GET_SESSION),
    ):
        result = _apply_document_ingestion_hook([doc])
    assert result == []


def test_document_ingestion_hook_all_invalid_sections_drops_document() -> None:
    """A non-empty list where every section has neither text nor image_file_id drops the doc."""
    doc = _make_doc()
    with (
        patch(
            _PATCH_EXECUTE_HOOK,
            return_value=DocumentIngestionResponse(
                sections=[DocumentIngestionSection()]
            ),
        ),
        patch(_PATCH_GET_SESSION),
    ):
        result = _apply_document_ingestion_hook([doc])
    assert result == []


def test_document_ingestion_hook_empty_sections_drops_document() -> None:
    doc = _make_doc()
    with (
        patch(
            _PATCH_EXECUTE_HOOK,
            return_value=DocumentIngestionResponse(sections=[]),
        ),
        patch(_PATCH_GET_SESSION),
    ):
        result = _apply_document_ingestion_hook([doc])
    assert result == []


def test_document_ingestion_hook_rewrites_text_sections() -> None:
    doc = _make_doc(sections=[TextSection(text="original", link="http://a.com")])
    with (
        patch(
            _PATCH_EXECUTE_HOOK,
            return_value=DocumentIngestionResponse(
                sections=[
                    DocumentIngestionSection(text="rewritten", link="http://b.com")
                ]
            ),
        ),
        patch(_PATCH_GET_SESSION),
    ):
        result = _apply_document_ingestion_hook([doc])
    assert len(result) == 1
    assert len(result[0].sections) == 1
    section = result[0].sections[0]
    assert isinstance(section, TextSection)
    assert section.text == "rewritten"
    assert section.link == "http://b.com"


def test_document_ingestion_hook_preserves_image_section_order() -> None:
    """Hook receives all sections including images and controls final ordering."""
    image = ImageSection(image_file_id="img-1", link=None)
    doc = _make_doc(
        sections=[TextSection(text="original", link=None), image],
    )
    # Hook moves the image before the text section
    with (
        patch(
            _PATCH_EXECUTE_HOOK,
            return_value=DocumentIngestionResponse(
                sections=[
                    DocumentIngestionSection(image_file_id="img-1", link=None),
                    DocumentIngestionSection(text="rewritten", link=None),
                ]
            ),
        ),
        patch(_PATCH_GET_SESSION),
    ):
        result = _apply_document_ingestion_hook([doc])
    assert len(result) == 1
    sections = result[0].sections
    assert len(sections) == 2
    assert (
        isinstance(sections[0], ImageSection) and sections[0].image_file_id == "img-1"
    )
    assert isinstance(sections[1], TextSection) and sections[1].text == "rewritten"


def test_document_ingestion_hook_mixed_batch() -> None:
    """Drop one doc, rewrite another, pass through a third."""
    doc_drop = _make_doc(doc_id="drop")
    doc_rewrite = _make_doc(doc_id="rewrite")
    doc_skip = _make_doc(doc_id="skip")

    def _side_effect(**kwargs: Any) -> Any:
        doc_id = kwargs["payload"]["document_id"]
        if doc_id == "drop":
            return DocumentIngestionResponse(sections=None)
        if doc_id == "rewrite":
            return DocumentIngestionResponse(
                sections=[DocumentIngestionSection(text="new text", link=None)]
            )
        return HookSkipped()

    with (
        patch(_PATCH_EXECUTE_HOOK, side_effect=_side_effect),
        patch(_PATCH_GET_SESSION),
    ):
        result = _apply_document_ingestion_hook([doc_drop, doc_rewrite, doc_skip])

    assert len(result) == 2
    ids = {d.id for d in result}
    assert ids == {"rewrite", "skip"}
    rewritten = next(d for d in result if d.id == "rewrite")
    assert isinstance(rewritten.sections[0], TextSection)
    assert rewritten.sections[0].text == "new text"


# ---------------------------------------------------------------------------
# process_image_sections
# ---------------------------------------------------------------------------

_PATCH_PREFIX = "onyx.indexing.indexing_pipeline"


@pytest.mark.parametrize(
    "attempt",
    [
        None,
        IndexAttemptMetadata(
            connector_id=3,
            credential_id=4,
            attempt_id=8,
            request_id="batch-request",
            batch_num=2,
        ),
    ],
)
@pytest.mark.parametrize("changed", [True, False])
def test_run_pipeline_owns_llm_enrichment_trace(
    attempt: IndexAttemptMetadata | None,
    changed: bool,
) -> None:
    search_settings = SimpleNamespace(enable_contextual_rag=False)
    expected_result = IndexingPipelineResult.empty(1)
    vision_llm = MagicMock()
    document = _make_image_doc("image-doc", [ImageSection(image_file_id="1")])

    active_ids: list[str] = []

    def index(**kwargs: Any) -> IndexingPipelineResult:
        if changed:
            docs = kwargs["document_batch"]
            kwargs["on_prepared"]({d.id for d in docs})
            active = get_current_trace()
            assert active is not None
            active_ids.append(active.trace_id)
            if len(docs) > 1:
                raise RuntimeError("retry individually")
        return expected_result

    with (
        patch(
            f"{_PATCH_PREFIX}.get_search_settings_by_id", return_value=search_settings
        ),
        patch(f"{_PATCH_PREFIX}.get_multipass_config"),
        patch(
            f"{_PATCH_PREFIX}.get_image_extraction_and_analysis_enabled",
            return_value=True,
        ),
        patch(
            f"{_PATCH_PREFIX}.get_default_llm_with_vision",
            return_value=vision_llm,
        ),
        patch(f"{_PATCH_PREFIX}._system_llm_enrichment_is_allowed", return_value=True),
        patch(
            f"{_PATCH_PREFIX}.index_doc_batch",
            side_effect=index,
        ) as index_doc_batch,
        patch(f"{_PATCH_PREFIX}.ensure_trace", wraps=ensure_trace) as ensure,
    ):
        result = run_indexing_pipeline(
            written_search_settings_id=1,
            document_batch=[document, _make_doc("other")],
            embedder=MagicMock(),
            document_index=MagicMock(),
            db_session=MagicMock(),
            tenant_id="tenant",
            adapter=MagicMock(index_attempt_metadata=attempt),
            chunker=MagicMock(),
        )

    assert not result.failures
    assert get_current_trace() is None
    if changed:
        assert len(active_ids) == 3 and len(set(active_ids)) == 1
    assert index_doc_batch.call_args.kwargs["image_summarization_llm"] is vision_llm
    if not changed:
        ensure.assert_not_called()
        return
    ensure.assert_called_once_with(
        INDEXING_PIPELINE_TRACE_NAME,
        metadata={
            "tenant_id": "tenant",
            **(
                {
                    "attempt_id": 8,
                    "connector_id": 3,
                    "request_id": "batch-request",
                    "batch_num": 2,
                }
                if attempt
                else {}
            ),
        },
        content_mode=TraceContentMode.METADATA_ONLY,
    )


def test_system_llm_enrichment_stops_at_global_limit() -> None:
    with patch(
        f"{_PATCH_PREFIX}.check_global_token_rate_limits",
        side_effect=OnyxError(OnyxErrorCode.RATE_LIMITED),
    ):
        assert not _system_llm_enrichment_is_allowed()


def _mock_file_store(image_map: dict[str, bytes]) -> MagicMock:
    """Build a fake file store that serves images from a dict."""
    store = MagicMock()

    def _read_file_record(file_id: str) -> MagicMock | None:
        if file_id not in image_map:
            return None
        record = MagicMock()
        record.display_name = file_id
        return record

    def _read_file(file_id: str) -> MagicMock:
        data = MagicMock()
        data.read.return_value = image_map[file_id]
        return data

    store.read_file_record = _read_file_record
    store.read_file = _read_file
    return store


def _make_image_doc(
    doc_id: str,
    sections: list[TextSection | ImageSection],
) -> Document:
    return Document(
        id=doc_id,
        title=f"Doc {doc_id}",
        semantic_identifier=doc_id,
        sections=sections,
        source=DocumentSource.FILE,
        metadata={},
    )


def test_unavailable_vision_llm_does_not_enable_spend_gate() -> None:
    search_settings = SimpleNamespace(enable_contextual_rag=False)
    expected_result = MagicMock()
    document = _make_image_doc("image-doc", [ImageSection(image_file_id="1")])

    with (
        patch(
            f"{_PATCH_PREFIX}.get_search_settings_by_id", return_value=search_settings
        ),
        patch(f"{_PATCH_PREFIX}.get_multipass_config"),
        patch(
            f"{_PATCH_PREFIX}.get_image_extraction_and_analysis_enabled",
            return_value=True,
        ),
        patch(f"{_PATCH_PREFIX}.get_default_llm_with_vision", return_value=None),
        patch(
            f"{_PATCH_PREFIX}._system_llm_enrichment_is_allowed"
        ) as enrichment_allowed,
        patch(
            f"{_PATCH_PREFIX}.index_doc_batch_with_handler",
            return_value=expected_result,
        ) as index_doc_batch_with_handler,
        patch(f"{_PATCH_PREFIX}.ensure_trace") as ensure,
    ):
        result = run_indexing_pipeline(
            written_search_settings_id=1,
            document_batch=[document],
            embedder=MagicMock(),
            document_index=MagicMock(),
            db_session=MagicMock(),
            tenant_id="tenant",
            adapter=MagicMock(),
            chunker=MagicMock(),
        )

    assert result is expected_result
    enrichment_allowed.assert_not_called()
    ensure.assert_not_called()
    assert (
        index_doc_batch_with_handler.call_args.kwargs["image_summarization_llm"] is None
    )
    assert index_doc_batch_with_handler.call_args.kwargs["llm_enrichment_allowed"]


def test_spend_limit_blocks_only_documents_with_images() -> None:
    image_doc = _make_image_doc(
        "image-doc",
        [TextSection(text="text", link="image-link"), ImageSection(image_file_id="1")],
    )
    text_doc = _make_image_doc("text-doc", [TextSection(text="text", link="text-link")])

    result = _partition_documents_blocked_by_llm_spend_limit(
        [image_doc, text_doc],
        enable_contextual_rag=False,
        enable_image_summarization=True,
        llm_enrichment_allowed=False,
    )

    assert result.documents == [text_doc]
    assert len(result.failures) == 1
    failure = result.failures[0]
    assert failure.failed_document is not None
    assert failure.failed_document.document_id == "image-doc"
    assert failure.failed_document.document_link == "image-link"
    assert "image summarization" in failure.failure_message


def test_spend_limit_blocks_all_contextual_rag_documents() -> None:
    image_doc = _make_image_doc("image-doc", [ImageSection(image_file_id="1")])
    text_doc = _make_image_doc("text-doc", [TextSection(text="text", link=None)])

    result = _partition_documents_blocked_by_llm_spend_limit(
        [image_doc, text_doc],
        enable_contextual_rag=True,
        enable_image_summarization=True,
        llm_enrichment_allowed=False,
    )

    assert result.documents == []
    assert {
        failure.failed_document.document_id
        for failure in result.failures
        if failure.failed_document is not None
    } == {"image-doc", "text-doc"}
    assert (
        "contextual RAG and image summarization" in result.failures[0].failure_message
    )
    assert "contextual RAG" in result.failures[1].failure_message


def test_spend_limit_partition_preserves_documents_when_allowed() -> None:
    document = _make_image_doc("doc", [ImageSection(image_file_id="1")])

    result = _partition_documents_blocked_by_llm_spend_limit(
        [document],
        enable_contextual_rag=True,
        enable_image_summarization=True,
        llm_enrichment_allowed=True,
    )

    assert result.documents == [document]
    assert result.failures == []


def test_index_batch_returns_spend_limit_failures_before_contextual_rag() -> None:
    document = _make_image_doc("doc", [TextSection(text="text", link="link")])
    adapter = MagicMock()
    adapter.connector_id = 1
    adapter.credential_id = 2
    adapter.index_attempt_metadata = None
    adapter.prepare.return_value = DocumentBatchPrepareContext(
        updatable_docs=[document],
        id_to_boost_map={},
    )
    chunker = MagicMock()

    with (
        patch(
            f"{_PATCH_PREFIX}._apply_document_ingestion_hook",
            side_effect=lambda documents: documents,
        ),
    ):
        result = index_doc_batch(
            written_search_settings_id=1,
            document_batch=[document],
            chunker=chunker,
            embedder=MagicMock(),
            document_index=MagicMock(),
            request_id=None,
            tenant_id="tenant",
            adapter=adapter,
            enable_contextual_rag=True,
            llm_enrichment_allowed=False,
        )

    assert result.total_docs == 1
    assert len(result.failures) == 1
    assert result.failures[0].failed_document is not None
    assert result.failures[0].failed_document.document_id == "doc"
    chunker.chunk.assert_not_called()


def _make_tabular_doc(doc_id: str, section: TabularSection) -> Document:
    return Document(
        id=doc_id,
        title=f"Doc {doc_id}",
        semantic_identifier=doc_id,
        sections=[section],
        source=DocumentSource.FILE,
        metadata={},
    )


def test_index_batch_skips_tabular_sections_that_reach_it() -> None:
    """A tabular section that reaches docprocessing (for example, in a batch
    staged before the option was set) becomes one placeholder before the change
    gate. Other sections and documents stay."""
    workbook = Document(
        id="workbook",
        title="Budget.xlsx",
        semantic_identifier="Budget.xlsx",
        sections=[
            TextSection(text="Notes", link="notes-link"),
            TabularSection(csv_file_id="sheet-1", link="sheet-1-link"),
            TabularSection(csv_file_id="sheet-2", link="sheet-2-link"),
        ],
        source=DocumentSource.GOOGLE_DRIVE,
        metadata={},
    )
    text_doc = _make_doc("text-doc")
    adapter = MagicMock()
    adapter.index_attempt_metadata = None
    adapter.prepare.return_value = None

    with patch(
        f"{_PATCH_PREFIX}._apply_document_ingestion_hook",
        side_effect=lambda documents: documents,
    ):
        index_doc_batch(
            written_search_settings_id=1,
            document_batch=[workbook, text_doc],
            chunker=MagicMock(),
            embedder=MagicMock(),
            document_index=MagicMock(),
            request_id=None,
            tenant_id="tenant",
            adapter=adapter,
            skip_spreadsheet_content=True,
        )

    prepared_workbook, prepared_text_doc = adapter.prepare.call_args.args[0]
    assert prepared_workbook.sections == [
        TextSection(text="Notes", link="notes-link"),
        TextSection(text=CONTENT_SKIPPED_PLACEHOLDER, link="sheet-1-link"),
    ]
    assert prepared_text_doc == text_doc


def test_skipped_spreadsheet_embeds_as_its_title(
    embedder: DefaultIndexingEmbedder,
) -> None:
    workbook = Document(
        id="workbook",
        title="Budget.xlsx",
        semantic_identifier="Budget.xlsx",
        sections=tabular_file_to_sections(
            BytesIO(b"unused"),
            file_name="Budget.xlsx",
            stage=lambda _content, _content_type: "unused",
            skip_content=True,
        ),
        source=DocumentSource.GOOGLE_DRIVE,
        metadata={},
    )
    chunker = Chunker(tokenizer=embedder.embedding_model.tokenizer)

    chunks = chunker.chunk(process_image_sections([workbook]))

    assert len(chunks) == 1
    assert chunks[0].content == CONTENT_SKIPPED_PLACEHOLDER
    assert chunks[0].title_prefix.startswith("Budget.xlsx")
    assert generate_enriched_content_for_chunk_embedding(chunks[0]).startswith(
        chunks[0].title_prefix + CONTENT_SKIPPED_PLACEHOLDER
    )


class TestProcessImageSections:
    """Validate that parallel image summarization places results in the
    correct section positions — especially under concurrent execution."""

    def _run(
        self,
        documents: list[Document],
        image_map: dict[str, bytes],
        summarize_side_effect: Any = None,
    ) -> list[Any]:
        """Helper that patches all external deps and calls process_image_sections."""
        if summarize_side_effect is None:

            def summarize_side_effect(
                **kwargs: Any,
            ) -> str:
                return f"summary-of-{kwargs['context_name']}"

        with (
            patch(
                f"{_PATCH_PREFIX}.get_image_extraction_and_analysis_enabled",
                return_value=True,
            ),
            patch(
                f"{_PATCH_PREFIX}.get_default_llm_with_vision",
                return_value=MagicMock(),
            ),
            patch(
                f"{_PATCH_PREFIX}.get_default_file_store",
                return_value=_mock_file_store(image_map),
            ),
            patch(
                f"{_PATCH_PREFIX}.summarize_image_with_error_handling",
                side_effect=summarize_side_effect,
            ),
        ):
            return process_image_sections(documents)

    def test_file_backed_tabular_preserved_with_llm(self) -> None:
        """A file-backed TabularSection keeps its csv_file_id through the
        image-processing rebuild (vision-LLM path)."""
        doc = _make_tabular_doc(
            "doc-fb", TabularSection(link="l", csv_file_id="fid-1", heading="Sheet1")
        )
        section = self._run([doc], image_map={})[0].processed_sections[0]
        assert isinstance(section, TabularSection)
        assert section.csv_file_id == "fid-1"
        assert section.text is None

    def test_file_backed_tabular_preserved_without_llm(self) -> None:
        """Same guarantee on the no-LLM path (image analysis disabled)."""
        doc = _make_tabular_doc(
            "doc-fb", TabularSection(link="l", csv_file_id="fid-2", heading="Sheet1")
        )
        with patch(
            f"{_PATCH_PREFIX}.get_image_extraction_and_analysis_enabled",
            return_value=False,
        ):
            section = process_image_sections([doc])[0].processed_sections[0]
        assert isinstance(section, TabularSection)
        assert section.csv_file_id == "fid-2"
        assert section.text is None

    def test_interleaved_sections_preserve_order(self) -> None:
        """Text and image sections must stay in their original positions."""
        doc = _make_image_doc(
            "doc1",
            [
                TextSection(text="text-0", link="link-0"),
                ImageSection(image_file_id="img-A"),
                TextSection(text="text-2", link="link-2"),
                ImageSection(image_file_id="img-B"),
                TextSection(text="text-4", link="link-4"),
            ],
        )
        image_map = {"img-A": b"aa", "img-B": b"bb"}
        result = self._run([doc], image_map)

        sections = result[0].processed_sections
        assert len(sections) == 5
        assert sections[0].text == "text-0"
        assert sections[1].text == "summary-of-img-A"
        assert sections[1].image_file_id == "img-A"
        assert sections[2].text == "text-2"
        assert sections[3].text == "summary-of-img-B"
        assert sections[3].image_file_id == "img-B"
        assert sections[4].text == "text-4"

    def test_multiple_documents_preserve_order(self) -> None:
        """Each document's sections must be independent and correctly ordered."""
        doc1 = _make_image_doc(
            "doc1",
            [
                ImageSection(image_file_id="img-1"),
                TextSection(text="middle", link=None),
                ImageSection(image_file_id="img-2"),
            ],
        )
        doc2 = _make_image_doc(
            "doc2",
            [
                TextSection(text="start", link=None),
                ImageSection(image_file_id="img-3"),
            ],
        )
        image_map = {"img-1": b"a", "img-2": b"b", "img-3": b"c"}
        result = self._run([doc1, doc2], image_map)

        s1 = result[0].processed_sections
        assert len(s1) == 3
        assert s1[0].text == "summary-of-img-1"
        assert s1[1].text == "middle"
        assert s1[2].text == "summary-of-img-2"

        s2 = result[1].processed_sections
        assert len(s2) == 2
        assert s2[0].text == "start"
        assert s2[1].text == "summary-of-img-3"

    def test_ordering_under_varied_latency(self) -> None:
        """Simulate threads finishing in random order — results must still
        land in the correct section positions."""
        num_images = 10
        sections: list[TextSection | ImageSection] = []
        image_map: dict[str, bytes] = {}
        for i in range(num_images):
            fid = f"img-{i}"
            sections.append(TextSection(text=f"text-{i}", link=None))
            sections.append(ImageSection(image_file_id=fid))
            image_map[fid] = f"data-{i}".encode()

        doc = _make_image_doc("doc1", sections)

        def _slow_summarize(**kwargs: Any) -> str:
            time.sleep(random.uniform(0.001, 0.02))
            return f"summary-of-{kwargs['context_name']}"

        result = self._run([doc], image_map, summarize_side_effect=_slow_summarize)

        ps = result[0].processed_sections
        assert len(ps) == num_images * 2
        for i in range(num_images):
            assert ps[i * 2].text == f"text-{i}"
            assert ps[i * 2 + 1].text == f"summary-of-img-{i}"
            assert ps[i * 2 + 1].image_file_id == f"img-{i}"

    def test_text_only_document_unchanged(self) -> None:
        doc = _make_image_doc(
            "doc1",
            [
                TextSection(text="hello", link="a"),
                TextSection(text="world", link="b"),
            ],
        )
        result = self._run([doc], {})

        sections = result[0].processed_sections
        assert len(sections) == 2
        assert sections[0].text == "hello"
        assert sections[1].text == "world"

    def test_missing_file_record_does_not_corrupt_order(self) -> None:
        """An image whose file record is missing should get a placeholder
        without shifting other sections."""
        doc = _make_image_doc(
            "doc1",
            [
                ImageSection(image_file_id="exists"),
                ImageSection(image_file_id="missing"),
                TextSection(text="after", link=None),
            ],
        )
        image_map = {"exists": b"data"}
        result = self._run([doc], image_map)

        sections = result[0].processed_sections
        assert len(sections) == 3
        assert sections[0].text == "summary-of-exists"
        assert sections[1].text == "[Image could not be processed]"
        assert sections[2].text == "after"

    def test_summarization_failure_does_not_corrupt_order(self) -> None:
        """If one summarization fails, other sections must be unaffected."""
        doc = _make_image_doc(
            "doc1",
            [
                ImageSection(image_file_id="ok"),
                ImageSection(image_file_id="fail"),
                ImageSection(image_file_id="ok2"),
            ],
        )
        image_map = {"ok": b"a", "fail": b"b", "ok2": b"c"}

        def _sometimes_fail(**kwargs: Any) -> str | None:
            if kwargs["context_name"] == "fail":
                raise ValueError("boom")
            return f"summary-of-{kwargs['context_name']}"

        result = self._run([doc], image_map, summarize_side_effect=_sometimes_fail)

        sections = result[0].processed_sections
        assert len(sections) == 3
        assert sections[0].text == "summary-of-ok"
        # allow_failures=True → None result → fallback text
        assert sections[1].text == "[Error processing image]"
        assert sections[2].text == "summary-of-ok2"


# ---------------------------------------------------------------------------
# content_hash
# ---------------------------------------------------------------------------


def _doc_with_text(title: str | None, *texts: str) -> Document:
    return Document(
        id="x",
        title=title,
        semantic_identifier="x",
        sections=[TextSection(text=t, link=None) for t in texts],
        source=DocumentSource.WEB,
        metadata={},
    )


def test_content_hash_is_stable() -> None:
    doc = _doc_with_text("Title", "Hello world")
    assert doc.content_hash() == doc.content_hash()


def test_content_hash_changes_with_text() -> None:
    doc1 = _doc_with_text("Title", "Hello world")
    doc2 = _doc_with_text("Title", "Hello world CHANGED")
    assert doc1.content_hash() != doc2.content_hash()


def test_content_hash_changes_with_title() -> None:
    doc1 = _doc_with_text("Title A", "Same content")
    doc2 = _doc_with_text("Title B", "Same content")
    assert doc1.content_hash() != doc2.content_hash()


def test_content_hash_none_title_treated_as_empty() -> None:
    doc_none = _doc_with_text(None, "content")
    doc_empty = _doc_with_text("", "content")
    assert doc_none.content_hash() == doc_empty.content_hash()


def test_content_hash_changes_with_metadata() -> None:
    doc1 = _doc_with_text("T", "content")
    doc1.doc_metadata = {"author": "Alice"}
    doc2 = _doc_with_text("T", "content")
    doc2.doc_metadata = {"author": "Bob"}
    assert doc1.content_hash() != doc2.content_hash()


def test_content_hash_metadata_key_order_is_irrelevant() -> None:
    doc1 = _doc_with_text("T", "content")
    doc1.doc_metadata = {"a": "1", "b": "2"}
    doc2 = _doc_with_text("T", "content")
    doc2.doc_metadata = {"b": "2", "a": "1"}
    assert doc1.content_hash() == doc2.content_hash()


def test_content_hash_ignores_semantic_identifier() -> None:
    doc1 = Document(
        id="x",
        title="T",
        semantic_identifier="old-name",
        sections=[TextSection(text="content", link=None)],
        source=DocumentSource.WEB,
        metadata={},
    )
    doc2 = Document(
        id="x",
        title="T",
        semantic_identifier="new-name",
        sections=[TextSection(text="content", link=None)],
        source=DocumentSource.WEB,
        metadata={},
    )
    assert doc1.content_hash() == doc2.content_hash()


def test_content_hash_changes_with_owners() -> None:
    from onyx.connectors.models import BasicExpertInfo

    doc1 = _doc_with_text("T", "content")
    doc1.primary_owners = [BasicExpertInfo(email="alice@example.com")]
    doc2 = _doc_with_text("T", "content")
    doc2.primary_owners = [BasicExpertInfo(email="bob@example.com")]
    assert doc1.content_hash() != doc2.content_hash()


def test_content_hash_owner_order_is_irrelevant() -> None:
    from onyx.connectors.models import BasicExpertInfo

    alice = BasicExpertInfo(email="alice@example.com")
    bob = BasicExpertInfo(email="bob@example.com")
    doc1 = _doc_with_text("T", "content")
    doc1.primary_owners = [alice, bob]
    doc2 = _doc_with_text("T", "content")
    doc2.primary_owners = [bob, alice]
    assert doc1.content_hash() == doc2.content_hash()


def test_content_hash_includes_image_file_id() -> None:
    doc_text_only = _doc_with_text("T", "text")
    doc_with_image = Document(
        id="x",
        title="T",
        semantic_identifier="x",
        sections=[
            TextSection(text="text", link=None),
            ImageSection(image_file_id="img-1"),
        ],
        source=DocumentSource.WEB,
        metadata={},
    )
    assert doc_text_only.content_hash() != doc_with_image.content_hash()


def test_content_hash_changes_when_image_file_id_changes() -> None:
    def _image_doc(file_id: str) -> Document:
        return Document(
            id="x",
            title="T",
            semantic_identifier="x",
            sections=[ImageSection(image_file_id=file_id)],
            source=DocumentSource.WEB,
            metadata={},
        )

    assert _image_doc("img-v1").content_hash() != _image_doc("img-v2").content_hash()


# ---------------------------------------------------------------------------
# get_docs_to_update — content hash skip
# ---------------------------------------------------------------------------


def _make_db_doc(
    doc_id: str,
    content_hash: str | None = None,
    doc_updated_at: datetime | None = None,
    source_mime_type: str | None = None,
    source_size_bytes: int | None = None,
) -> MagicMock:
    db_doc = MagicMock()
    db_doc.id = doc_id
    db_doc.content_hash = content_hash
    db_doc.doc_updated_at = doc_updated_at
    db_doc.source_mime_type = source_mime_type
    db_doc.source_size_bytes = source_size_bytes
    db_doc.external_user_emails = []
    db_doc.external_user_group_ids = []
    db_doc.is_public = False
    return db_doc


def test_get_docs_to_update_new_doc_always_included() -> None:
    doc = _doc_with_text("Title", "content")
    doc.id = "new-doc"
    docs, hashes = get_docs_to_update([doc], db_docs=[])
    assert len(docs) == 1
    assert "new-doc" in hashes


def test_get_docs_to_update_hash_match_skips_doc_without_timestamp() -> None:
    """Hash skip applies only when doc_updated_at is absent (e.g. web connector)."""
    doc = _doc_with_text("Title", "unchanged content")
    doc.id = "doc1"
    doc.doc_updated_at = None
    stored_hash = doc.content_hash()
    db_doc = _make_db_doc("doc1", content_hash=stored_hash)

    docs, hashes = get_docs_to_update([doc], db_docs=[db_doc])
    assert docs == []
    assert hashes == {}


def test_get_docs_to_update_hash_not_consulted_when_timestamp_available() -> None:
    """When doc_updated_at advances, the document must be re-indexed even if the
    hash matches — e.g. GDrive in-place image replacement keeps image_file_id
    the same but the image bytes changed."""
    old_time = datetime(2020, 1, 1, tzinfo=timezone.utc)
    new_time = datetime(2021, 1, 1, tzinfo=timezone.utc)
    doc = _doc_with_text("Title", "same text")
    doc.id = "doc1"
    doc.doc_updated_at = new_time
    stored_hash = doc.content_hash()  # hash matches — text unchanged
    db_doc = _make_db_doc("doc1", content_hash=stored_hash, doc_updated_at=old_time)

    docs, hashes = get_docs_to_update([doc], db_docs=[db_doc])
    assert len(docs) == 1  # timestamp advanced → must re-index despite hash match
    assert "doc1" in hashes


def test_get_docs_to_update_hash_mismatch_includes_doc() -> None:
    doc = _doc_with_text("Title", "new content")
    doc.id = "doc1"
    db_doc = _make_db_doc("doc1", content_hash="stale_hash_abc123")

    docs, hashes = get_docs_to_update([doc], db_docs=[db_doc])
    assert len(docs) == 1
    assert docs[0].id == "doc1"
    assert hashes["doc1"] == doc.content_hash()


def test_get_docs_to_update_null_hash_always_included() -> None:
    """Null hash (pre-migration doc) must be indexed to populate the hash."""
    doc = _doc_with_text("Title", "content")
    doc.id = "doc1"
    db_doc = _make_db_doc("doc1", content_hash=None)

    docs, hashes = get_docs_to_update([doc], db_docs=[db_doc])
    assert len(docs) == 1
    assert "doc1" in hashes


def test_get_docs_to_update_time_skip_still_works() -> None:
    """The existing doc_updated_at skip should still apply before the hash check."""
    doc = _doc_with_text("Title", "content")
    doc.id = "doc1"
    old_time = datetime(2020, 1, 1, tzinfo=timezone.utc)
    doc.doc_updated_at = old_time
    db_doc = _make_db_doc("doc1", content_hash=None, doc_updated_at=old_time)

    docs, hashes = get_docs_to_update([doc], db_docs=[db_doc])
    assert docs == []
    assert hashes == {}


def test_get_docs_to_update_permission_change_bypasses_deduplication() -> None:
    updated_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
    doc = _doc_with_text("Title", "unchanged content")
    doc.id = "doc1"
    doc.doc_updated_at = updated_at
    doc.external_access = ExternalAccess(
        external_user_emails={"latest@example.com"},
        external_user_group_ids={"onedrive_latest-group"},
        is_public=False,
    )
    db_doc = _make_db_doc(
        "doc1",
        content_hash=doc.content_hash(),
        doc_updated_at=updated_at,
    )
    db_doc.external_user_emails = ["former@example.com"]
    db_doc.external_user_group_ids = ["onedrive_former-group"]

    docs, hashes = get_docs_to_update([doc], db_docs=[db_doc])

    assert docs == [doc]
    assert hashes == {"doc1": doc.content_hash()}


def _unchanged_box_doc_with_groups(
    group_ids: set[str], stored_group_ids: list[str]
) -> tuple[Document, MagicMock]:
    updated_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
    doc = _doc_with_text("Title", "unchanged content")
    doc.id = "doc1"
    doc.source = DocumentSource.BOX
    doc.doc_updated_at = updated_at
    doc.external_access = ExternalAccess(
        external_user_emails=set(),
        external_user_group_ids=group_ids,
        is_public=False,
    )
    db_doc = _make_db_doc(
        "doc1",
        content_hash=doc.content_hash(),
        doc_updated_at=updated_at,
    )
    db_doc.external_user_group_ids = stored_group_ids
    return doc, db_doc


def test_get_docs_to_update_compares_bare_group_ids_in_stored_form() -> None:
    """Box yields bare ids and storage adds the prefix, so the stored form of
    the same groups is no change."""
    doc, db_doc = _unchanged_box_doc_with_groups(
        {"Eng-Team", "box-group-1"}, ["box_eng-team", "box_box-group-1"]
    )

    docs, hashes = get_docs_to_update([doc], db_docs=[db_doc])

    assert docs == []
    assert hashes == {}


def test_get_docs_to_update_bare_group_ids_stored_bare_are_a_change() -> None:
    """Rows stored bare before the storage prefix are re-written once."""
    doc, db_doc = _unchanged_box_doc_with_groups({"box-group-1"}, ["box-group-1"])

    docs, _ = get_docs_to_update([doc], db_docs=[db_doc])

    assert docs == [doc]


def test_get_docs_to_update_added_bare_group_id_is_a_change() -> None:
    doc, db_doc = _unchanged_box_doc_with_groups(
        {"box-group-1", "box-group-2"}, ["box_box-group-1"]
    )

    docs, _ = get_docs_to_update([doc], db_docs=[db_doc])

    assert docs == [doc]


def test_get_docs_to_update_skips_access_owned_elsewhere() -> None:
    """A SharePoint document whose access OneDrive owns keeps OneDrive's stored
    access, so SharePoint's different access is no change."""
    doc, db_doc = _unchanged_box_doc_with_groups(
        {"sharepoint-group"}, ["onedrive_onedrive-group"]
    )

    docs, _ = get_docs_to_update(
        [doc], db_docs=[db_doc], access_owned_elsewhere=frozenset({doc.id})
    )
    assert docs == []

    docs, _ = get_docs_to_update([doc], db_docs=[db_doc])
    assert docs == [doc]


def test_get_docs_to_update_new_source_info_bypasses_both_gates_once() -> None:
    """A type or size the source newly reports is otherwise skipped forever by an
    unchanged timestamp and hash. Matching or no longer reported values skip."""
    updated_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
    doc = _doc_with_text("Title", "unchanged content")
    doc.id = "doc1"
    doc.doc_updated_at = updated_at

    def db_doc(mime_type: str | None, size_bytes: int | None) -> MagicMock:
        return _make_db_doc(
            "doc1",
            content_hash=doc.content_hash(),
            doc_updated_at=updated_at,
            source_mime_type=mime_type,
            source_size_bytes=size_bytes,
        )

    cases = [
        # (incoming type, incoming size, stored type, stored size, updates)
        ("application/pdf", 2048, None, None, True),
        ("application/pdf", 2048, "application/pdf", None, True),
        ("application/pdf", 4096, "application/pdf", 2048, True),
        ("application/pdf", 2048, "application/pdf", 2048, False),
        (None, None, "application/pdf", 2048, False),
    ]
    for ignore_timestamp_gate in (False, True):
        for mime_type, size_bytes, stored_type, stored_size, updates in cases:
            doc.source_mime_type = mime_type
            doc.source_size_bytes = size_bytes
            docs, hashes = get_docs_to_update(
                [doc],
                db_docs=[db_doc(stored_type, stored_size)],
                ignore_timestamp_gate=ignore_timestamp_gate,
            )
            assert docs == ([doc] if updates else [])
            assert hashes == ({"doc1": doc.content_hash()} if updates else {})


def test_get_docs_to_update_mixed_batch() -> None:
    """Unchanged doc is skipped; changed doc is included."""
    doc_unchanged = _doc_with_text("T", "same")
    doc_unchanged.id = "unchanged"
    doc_changed = _doc_with_text("T", "different now")
    doc_changed.id = "changed"

    db_unchanged = _make_db_doc("unchanged", content_hash=doc_unchanged.content_hash())
    db_changed = _make_db_doc("changed", content_hash="old_hash")

    docs, hashes = get_docs_to_update(
        [doc_unchanged, doc_changed], db_docs=[db_unchanged, db_changed]
    )
    assert len(docs) == 1
    assert docs[0].id == "changed"
    assert "changed" in hashes
    assert "unchanged" not in hashes


def test_get_docs_to_update_secondary_build_ignores_content_hash_gate() -> None:
    """FUTURE/secondary build (ignore_content_hash_gate=True) must NOT hash-skip.

    content_hash is a single column shared by both indices but tracks only the
    PRESENT/live index. A matching hash means PRESENT already has the doc — it
    says nothing about the FUTURE index being built. Honoring the gate here is
    the #11159 regression: the secondary write gets suppressed and FUTURE never
    receives the doc (swap deadlock / stale promotion). The gate must be bypassed.
    """
    doc = _doc_with_text("Title", "unchanged content")
    doc.id = "doc1"
    doc.doc_updated_at = None
    stored_hash = doc.content_hash()  # PRESENT already indexed this exact content
    db_doc = _make_db_doc("doc1", content_hash=stored_hash)

    # Default (PRESENT write): hash matches → skipped, as before.
    present_docs, _ = get_docs_to_update([doc], db_docs=[db_doc])
    assert present_docs == []

    # Secondary/FUTURE write: gate bypassed → doc still indexed into FUTURE.
    future_docs, future_hashes = get_docs_to_update(
        [doc], db_docs=[db_doc], ignore_content_hash_gate=True
    )
    assert len(future_docs) == 1
    assert future_docs[0].id == "doc1"
    assert "doc1" in future_hashes


def test_post_index_leaves_chunk_count_alone_for_a_failed_write() -> None:
    """A failed write left the old chunks in place, so the new count would
    describe an index state that does not exist - and would hide the document
    from any sweep that looks for an outdated chunk count."""
    context = MagicMock()
    context.updatable_docs = [
        MagicMock(id="written", doc_updated_at=None, doc_created_at=None),
        MagicMock(id="failed", doc_updated_at=None, doc_created_at=None),
    ]
    enrichment = MagicMock(doc_id_to_new_chunk_cnt={"written": 3, "failed": 3})

    adapter = DocumentIndexingBatchAdapter(
        connector_id=1,
        credential_id=1,
        tenant_id="t",
        index_attempt_metadata=MagicMock(connector_id=1, credential_id=1),
    )

    module = "onyx.indexing.adapters.document_indexing_adapter"
    with (
        patch(f"{module}.update_docs_chunk_count__no_commit") as update_chunk_count,
        patch(f"{module}.update_docs_updated_at__no_commit"),
        patch(f"{module}.update_docs_created_at__no_commit"),
        patch(f"{module}.update_docs_last_modified__no_commit"),
        patch(f"{module}.mark_document_as_indexed_for_cc_pair__no_commit"),
        patch(f"{module}.update_chunk_boost_components__no_commit"),
    ):
        adapter.post_index(
            context=context,
            updatable_chunk_data=[],
            filtered_documents=[],
            enrichment=enrichment,
            db_session=MagicMock(),
            index_to_secondary=False,
            failed_document_ids={"failed"},
        )

    assert update_chunk_count.call_args.kwargs["document_ids"] == ["written"]


def test_post_index_keeps_the_old_modified_time_for_a_failed_write() -> None:
    """The stored modified time marks the version in the index. A failed write
    left the old version there, so the run that lists the new version again
    must not read it as indexed."""
    new_time = datetime(2026, 1, 1, tzinfo=timezone.utc)
    context = MagicMock()
    context.updatable_docs = [
        MagicMock(id="written", doc_updated_at=new_time, doc_created_at=None),
        MagicMock(id="failed", doc_updated_at=new_time, doc_created_at=None),
    ]
    adapter = DocumentIndexingBatchAdapter(
        connector_id=1,
        credential_id=1,
        tenant_id="t",
        index_attempt_metadata=MagicMock(connector_id=1, credential_id=1),
    )

    module = "onyx.indexing.adapters.document_indexing_adapter"
    with (
        patch(f"{module}.update_docs_chunk_count__no_commit"),
        patch(f"{module}.update_docs_updated_at__no_commit") as update_updated_at,
        patch(f"{module}.update_docs_created_at__no_commit"),
        patch(f"{module}.update_docs_last_modified__no_commit"),
        patch(f"{module}.mark_document_as_indexed_for_cc_pair__no_commit"),
        patch(f"{module}.update_chunk_boost_components__no_commit"),
    ):
        adapter.post_index(
            context=context,
            updatable_chunk_data=[],
            filtered_documents=[],
            enrichment=MagicMock(doc_id_to_new_chunk_cnt={}),
            db_session=MagicMock(),
            index_to_secondary=False,
            failed_document_ids={"failed"},
        )

    assert update_updated_at.call_args.kwargs["ids_to_new_updated_at"] == {
        "written": new_time
    }


def test_post_index_keeps_the_modified_time_for_a_future_write() -> None:
    """A FUTURE write goes to the secondary index. The stored modified time
    marks the version in PRESENT, so the write must not move it: a FUTURE
    attempt that fails before the swap would make PRESENT skip the change."""
    new_time = datetime(2026, 1, 1, tzinfo=timezone.utc)
    context = MagicMock()
    context.updatable_docs = [
        MagicMock(id="written", doc_updated_at=new_time, doc_created_at=None)
    ]
    adapter = DocumentIndexingBatchAdapter(
        connector_id=1,
        credential_id=1,
        tenant_id="t",
        index_attempt_metadata=MagicMock(connector_id=1, credential_id=1),
    )

    module = "onyx.indexing.adapters.document_indexing_adapter"
    with (
        patch(f"{module}.update_docs_chunk_count__no_commit"),
        patch(f"{module}.update_docs_updated_at__no_commit") as update_updated_at,
        patch(f"{module}.update_docs_created_at__no_commit"),
        patch(f"{module}.update_docs_last_modified__no_commit"),
        patch(f"{module}.mark_document_as_indexed_for_cc_pair__no_commit"),
        patch(f"{module}.update_chunk_boost_components__no_commit"),
    ):
        adapter.post_index(
            context=context,
            updatable_chunk_data=[],
            filtered_documents=[],
            enrichment=MagicMock(doc_id_to_new_chunk_cnt={}),
            db_session=MagicMock(),
            index_to_secondary=True,
            failed_document_ids=set(),
        )

    assert update_updated_at.call_args.kwargs["ids_to_new_updated_at"] == {}


def test_ancestors_come_from_the_raw_id_whenever_the_document_has_one() -> None:
    """Docfetching resolves every connector document's node id, falling back to
    the SOURCE node when the cache misses, and that fallback is indistinguishable
    from a document that really sits at the root. Resolving the raw id refreshes
    the cache and recovers the real ancestry, so it wins while it is there."""
    adapter = DocumentIndexingBatchAdapter(
        connector_id=1,
        credential_id=1,
        tenant_id="t",
        index_attempt_metadata=MagicMock(connector_id=1, credential_id=1),
    )
    crawled = MagicMock(
        id="crawled",
        source=DocumentSource.GOOGLE_DRIVE,
        parent_hierarchy_raw_node_id="folder-abc",
        # What docfetching fell back to when the raw id missed the cache.
        parent_hierarchy_node_id=1,
    )
    rebuilt = MagicMock(
        id="rebuilt",
        source=DocumentSource.GOOGLE_DRIVE,
        parent_hierarchy_raw_node_id=None,
        parent_hierarchy_node_id=42,
    )

    module = "onyx.indexing.adapters.document_indexing_adapter"
    with (
        patch(f"{module}.get_redis_client"),
        patch(f"{module}.get_ancestors_from_raw_id", return_value=[7, 1]) as from_raw,
        patch(f"{module}.get_ancestors_from_node_id", return_value=[42]) as from_node,
    ):
        ancestors = adapter._get_ancestor_ids_for_documents(
            [crawled, rebuilt], "t", MagicMock()
        )

    assert ancestors == {"crawled": [7, 1], "rebuilt": [42]}
    assert from_raw.call_args.kwargs["parent_hierarchy_raw_node_id"] == "folder-abc"
    assert from_node.call_args.kwargs["node_id"] == 42


def test_content_hash_is_blind_to_tabular_content() -> None:
    """A tabular document's hash never moves when its sheets change.

    content_hash() walks TextSections and ImageSections only, so two workbooks
    with different staged CSVs hash the same. This is why the tabular re-chunk
    migration has to pass force_update: without it the content-hash gate skips
    every spreadsheet and the migration is a silent no-op.
    """

    def _tabular_doc(csv_file_id: str) -> Document:
        return Document(
            id="book",
            title="Book",
            semantic_identifier="book.xlsx",
            sections=[TabularSection(csv_file_id=csv_file_id, link="l")],
            source=DocumentSource.FILE,
            metadata={},
        )

    assert (
        _tabular_doc("csv-v1").content_hash() == _tabular_doc("csv-v2").content_hash()
    )


def _run_batch_to_stamp(
    *, locked_status: IndexModelStatus | None, stamp_content_hash: bool = True
) -> MagicMock:
    """Runs one document through the real index_doc_batch with the vector write
    mocked out and returns the content-hash stamp mock. `locked_status` is what
    the share-locked settings row reports, None when the row is gone."""
    document = _make_doc("doc")
    adapter = MagicMock()
    adapter.connector_id = 1
    adapter.credential_id = 2
    adapter.index_attempt_metadata = None
    adapter.prepare.return_value = DocumentBatchPrepareContext(
        updatable_docs=[document],
        id_to_boost_map={},
        doc_id_to_content_hash={"doc": "hash-1"},
    )
    adapter.lock_context.return_value = _make_ctx()
    adapter.prepare_enrichment.return_value = MagicMock(
        doc_id_to_previous_chunk_cnt={}, doc_id_to_new_chunk_cnt={}
    )
    chunker = MagicMock()
    chunker.chunk.return_value = []
    embedding_result = MagicMock(successful_chunk_ids=[], connector_failures=[])
    chunk_store = MagicMock()
    chunk_store.stream.return_value = iter([])
    embed_ctx = _make_ctx()
    embed_ctx.__enter__ = MagicMock(return_value=(embedding_result, chunk_store))
    locked = None if locked_status is None else MagicMock(status=locked_status)

    with (
        patch(
            f"{_PATCH_PREFIX}._apply_document_ingestion_hook",
            side_effect=lambda documents: documents,
        ),
        patch(f"{_PATCH_PREFIX}.embed_and_stream", return_value=embed_ctx),
        patch(
            f"{_PATCH_PREFIX}.write_chunks_to_vector_db_with_backoff",
            return_value=([MagicMock(document_id="doc", already_existed=False)], []),
        ),
        patch(
            f"{_PATCH_PREFIX}.lock_search_settings_for_share", return_value=locked
        ) as lock,
        patch(f"{_PATCH_PREFIX}.update_docs_content_hash__no_commit") as stamp,
        patch(f"{_PATCH_PREFIX}._maybe_push_documents"),
    ):
        index_doc_batch(
            document_batch=[document],
            chunker=chunker,
            embedder=MagicMock(),
            document_index=MagicMock(),
            request_id=None,
            tenant_id="tenant",
            adapter=adapter,
            written_search_settings_id=7,
            stamp_content_hash=stamp_content_hash,
        )
    if stamp_content_hash:
        # The lock is taken on the settings the batch wrote into, by id.
        lock.assert_called_once()
        assert lock.call_args.args[1] == 7
    return stamp


def test_hash_is_stamped_only_when_the_written_settings_are_present() -> None:
    """The content hash describes what PRESENT holds. A batch whose settings are
    PRESENT at commit stamps it; one whose settings were swapped out (PAST), are
    still FUTURE, or are gone wrote into another index and leaves the row alone,
    so the next poll re-indexes the document."""
    stamp = _run_batch_to_stamp(locked_status=IndexModelStatus.PRESENT)
    stamp.assert_called_once()
    assert stamp.call_args.kwargs["ids_to_new_hash"] == {"doc": "hash-1"}

    for status in (IndexModelStatus.PAST, IndexModelStatus.FUTURE, None):
        stamp = _run_batch_to_stamp(locked_status=status)
        stamp.assert_not_called()


def test_pipeline_configures_from_the_written_settings() -> None:
    """Chunking and enrichment follow the row whose index the batch writes,
    looked up by the id the caller resolved, not by status."""
    search_settings = SimpleNamespace(enable_contextual_rag=False)
    with (
        patch(
            f"{_PATCH_PREFIX}.get_search_settings_by_id", return_value=search_settings
        ) as lookup,
        patch(f"{_PATCH_PREFIX}.get_multipass_config"),
        patch(
            f"{_PATCH_PREFIX}.get_image_extraction_and_analysis_enabled",
            return_value=False,
        ),
        patch(f"{_PATCH_PREFIX}.index_doc_batch_with_handler") as handler,
        patch(f"{_PATCH_PREFIX}.ensure_trace", return_value=nullcontext()),
    ):
        run_indexing_pipeline(
            written_search_settings_id=7,
            document_batch=[],
            embedder=MagicMock(),
            document_index=MagicMock(),
            db_session=MagicMock(),
            tenant_id="tenant",
            adapter=MagicMock(),
            chunker=MagicMock(),
        )
    assert lookup.call_args.args[1] == 7
    assert handler.call_args.kwargs["written_search_settings_id"] == 7


def test_caller_can_skip_the_hash_stamp() -> None:
    """A targeted re-index leaves the hash alone even on PRESENT, so a failed
    FUTURE twin cannot make the post-swap poll skip the doc."""
    stamp = _run_batch_to_stamp(
        locked_status=IndexModelStatus.PRESENT, stamp_content_hash=False
    )
    stamp.assert_not_called()
