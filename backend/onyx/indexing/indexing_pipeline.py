import time
from collections import defaultdict
from collections.abc import Callable, Generator, Iterator
from contextlib import ExitStack, contextmanager
from typing import NamedTuple, Protocol

import sentry_sdk
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from onyx.access.utils import build_ext_group_names_for_storage
from onyx.configs.app_configs import (
    ENABLE_CONTEXTUAL_RAG,
    MAX_CHUNKS_PER_DOC_BATCH,
    MAX_DOCUMENT_CHARS,
    MAX_TOKENS_FOR_FULL_INCLUSION,
    USE_CHUNK_SUMMARY,
    USE_DOCUMENT_SUMMARY,
)
from onyx.configs.chat_configs import CONTEXTUAL_RAG_LLM_TIMEOUT
from onyx.configs.constants import DocumentSource
from onyx.configs.llm_configs import get_image_extraction_and_analysis_enabled
from onyx.connectors.cross_connector_utils.miscellaneous_utils import (
    get_experts_stores_representations,
)
from onyx.connectors.cross_connector_utils.tabular_section_utils import (
    CONTENT_SKIPPED_PLACEHOLDER,
)
from onyx.connectors.models import (
    ConnectorFailure,
    ConnectorStopSignal,
    Document,
    DocumentFailure,
    ImageSection,
    IndexAttemptMetadata,
    IndexingDocument,
    Section,
    SectionType,
    TabularSection,
    TextSection,
)
from onyx.db.connector_credential_pair import get_connector_credential_pair
from onyx.db.document import (
    get_documents_by_ids,
    get_onedrive_permission_owned_doc_ids,
    update_docs_content_hash__no_commit,
    update_docs_source_info__no_commit,
    upsert_document_by_connector_credential_pair,
    upsert_documents,
    without_connector_owned_files,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccessType, HookPoint
from onyx.db.hierarchy import link_hierarchy_nodes_to_documents
from onyx.db.index_attempt_metrics import (
    IndexAttemptStage,
    safe_record_single_event_if_set,
    time_stage_if_set,
)
from onyx.db.models import Document as DBDocument
from onyx.db.models import IndexModelStatus
from onyx.db.search_settings import (
    get_search_settings_by_id,
    lock_search_settings_for_share,
)
from onyx.db.tag import upsert_document_tags_batch
from onyx.db.tag_models import DocumentTagInput
from onyx.document_index.document_index_utils import get_multipass_config
from onyx.document_index.document_metadata import DocumentMetadata
from onyx.document_index.interfaces import (
    DocumentIndex,
    DocumentInsertionRecord,
    IndexingMetadata,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_processing.image_summarization import summarize_image_with_error_handling
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.staging import promote_staged_file
from onyx.hooks.executor import HookSkipped, HookSoftFailed, execute_hook
from onyx.hooks.points.document_ingestion import (
    DocumentIngestionOwner,
    DocumentIngestionPayload,
    DocumentIngestionResponse,
    DocumentIngestionSection,
)
from onyx.indexing.chunk_batch_store import ChunkBatchStore
from onyx.indexing.chunker import Chunker
from onyx.indexing.document_push import (
    DocumentPushPayload,
    DocumentPushResponse,
    get_document_push_config,
    push_document_via_config,
)
from onyx.indexing.embedder import IndexingEmbedder, embed_chunks_with_failure_handling
from onyx.indexing.models import (
    DocAwareChunk,
    DocMetadataAwareIndexChunk,
    IndexingBatchAdapter,
    UpdatableChunkData,
)
from onyx.indexing.vector_db_insertion import write_chunks_to_vector_db_with_backoff
from onyx.llm.factory import (
    get_contextual_rag_llm_for_search_settings,
    get_default_llm_with_vision,
)
from onyx.llm.interfaces import LLM, GenerationContext
from onyx.llm.models import (
    GenerationOptions,
    GenerationRequest,
    ReasoningEffort,
    UserMessage,
)
from onyx.llm.utils import MAX_CONTEXT_TOKENS
from onyx.natural_language_processing.utils import (
    BaseTokenizer,
    get_tokenizer,
    tokenizer_trim_middle,
)
from onyx.prompts.contextual_retrieval import (
    CONTEXTUAL_RAG_PROMPT1,
    CONTEXTUAL_RAG_PROMPT2,
    DOCUMENT_SUMMARY_PROMPT,
)
from onyx.server.query_and_chat.token_limit import check_global_token_rate_limits
from onyx.tracing.flows import LLMFlow
from onyx.tracing.framework.create import ensure_trace
from onyx.tracing.framework.traces import TraceContentMode
from onyx.utils.batching import batch_generator
from onyx.utils.fleet_telemetry import emit_stage_counter
from onyx.utils.logger import setup_logger
from onyx.utils.postgres_sanitization import sanitize_documents_for_postgres
from onyx.utils.threadpool_concurrency import run_functions_tuples_in_parallel
from onyx.utils.timing import log_function_time
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()

MAX_CONTEXTUAL_RAG_WORKERS = 128  # Assume 8mb of memory per worker
MAX_IMAGE_WORKERS = 16
CONTEXTUAL_RAG_ENRICHMENT_NAME = "contextual RAG"
IMAGE_SUMMARIZATION_ENRICHMENT_NAME = "image summarization"
LLM_ENRICHMENT_SPEND_LIMIT_FAILURE_MESSAGE = (
    "Document requires {enrichments}, but the workspace global LLM usage limit "
    "has been reached. Adjust the limit or wait for it to reset, then retry."
)
INDEXING_PIPELINE_TRACE_NAME = "indexing_pipeline"

# Contextual-RAG doc/chunk summaries are a short, non-reasoning task. On a reasoning
# model the hidden reasoning tokens consume the small MAX_CONTEXT_TOKENS budget and the
# visible summary returns empty, so disable reasoning for these calls.
CONTEXTUAL_RAG_REASONING_EFFORT = ReasoningEffort.OFF


class DocumentPushFailure(Exception):
    """The push to the external sink failed after the documents were written
    and their content hashes committed. Retrying the batch per document would
    skip them as unchanged and lose the failure, so the batch fails as is."""


class _DocsToUpdateResult(NamedTuple):
    updatable_docs: list[Document]
    doc_id_to_content_hash: dict[str, str]


class _PendingImageSummarization(BaseModel):
    """An image section awaiting LLM summarization."""

    section: Section
    image_data: bytes
    context_name: str

    model_config = ConfigDict(arbitrary_types_allowed=True)


class DocumentBatchPrepareContext(BaseModel):
    updatable_docs: list[Document]
    id_to_boost_map: dict[str, int]
    indexable_docs: list[IndexingDocument] = []
    doc_id_to_content_hash: dict[str, str] = {}
    model_config = ConfigDict(arbitrary_types_allowed=True)


class _LLMEnrichmentPartition(BaseModel):
    documents: list[Document]
    failures: list[ConnectorFailure]


class IndexingPipelineResult(BaseModel):
    # number of documents that are completely new (e.g. did
    # not exist as a part of this OR any other connector)
    new_docs: int
    # NOTE: need total_docs, since the pipeline can skip some docs
    # (e.g. not even insert them into Postgres)
    total_docs: int
    # number of chunks that were inserted into the document index
    total_chunks: int

    failures: list[ConnectorFailure]

    @classmethod
    def empty(cls, total_docs: int) -> "IndexingPipelineResult":
        return cls(
            new_docs=0,
            total_docs=total_docs,
            total_chunks=0,
            failures=[],
        )


class ChunkEmbeddingResult(BaseModel):
    successful_chunk_ids: list[tuple[int, str]]  # (chunk_id, document_id)
    connector_failures: list[ConnectorFailure]


class IndexingPipelineProtocol(Protocol):
    def __call__(
        self,
        document_batch: list[Document],
        index_attempt_metadata: IndexAttemptMetadata,
    ) -> IndexingPipelineResult: ...


def _upsert_documents_in_db(
    documents: list[Document],
    index_attempt_metadata: IndexAttemptMetadata,
    db_session: Session,
) -> None:
    cc_pair = get_connector_credential_pair(
        db_session,
        index_attempt_metadata.connector_id,
        index_attempt_metadata.credential_id,
    )
    # Only perm-synced pairs may write source ACLs.
    keep_external_access = cc_pair is not None and cc_pair.access_type.is_perm_synced()

    # Metadata here refers to basic document info, not metadata about the actual content
    document_metadata_list: list[DocumentMetadata] = []
    for doc in documents:
        first_link = next(
            (section.link for section in doc.sections if section.link), ""
        )
        db_doc_metadata = DocumentMetadata(
            connector_id=index_attempt_metadata.connector_id,
            credential_id=index_attempt_metadata.credential_id,
            document_id=doc.id,
            semantic_identifier=doc.semantic_identifier,
            first_link=first_link,
            primary_owners=get_experts_stores_representations(doc.primary_owners),
            secondary_owners=get_experts_stores_representations(doc.secondary_owners),
            from_ingestion_api=doc.from_ingestion_api,
            external_access=doc.external_access if keep_external_access else None,
            doc_metadata=doc.doc_metadata,
            # parent_hierarchy_node_id is resolved in docfetching using Redis cache
            parent_hierarchy_node_id=doc.parent_hierarchy_node_id,
            file_id=doc.file_id,
            source_mime_type=doc.source_mime_type,
            source_size_bytes=doc.source_size_bytes,
        )
        document_metadata_list.append(db_doc_metadata)

    upsert_documents(
        db_session,
        document_metadata_list,
        source=documents[0].source if documents else None,
    )

    # Insert document content metadata
    upsert_document_tags_batch(
        documents=[
            DocumentTagInput(
                document_id=doc.id, source=doc.source, metadata=doc.metadata
            )
            for doc in documents
        ],
        db_session=db_session,
    )


def _get_failed_doc_ids(failures: list[ConnectorFailure]) -> set[str]:
    """Extract document IDs from a list of connector failures."""
    return {f.failed_document.document_id for f in failures if f.failed_document}


def _embed_chunks_to_store(
    chunks: list[DocAwareChunk],
    embedder: IndexingEmbedder,
    tenant_id: str,
    request_id: str | None,
    store: ChunkBatchStore,
) -> ChunkEmbeddingResult:
    """Embed chunks in batches, spilling each batch to *store*.

    If a document fails embedding in any batch, its chunks are excluded from
    all batches (including earlier ones already written) so that the output
    is all-or-nothing per document.
    """
    successful_chunk_ids: list[tuple[int, str]] = []
    all_embedding_failures: list[ConnectorFailure] = []
    # Track failed doc IDs across all batches so that a failure in batch N
    # causes chunks for that doc to be skipped in batch N+1 and stripped
    # from earlier batches.
    all_failed_doc_ids: set[str] = set()

    for batch_idx, chunk_batch in enumerate(
        batch_generator(chunks, MAX_CHUNKS_PER_DOC_BATCH)
    ):
        # Skip chunks belonging to documents that failed in earlier batches.
        chunk_batch = [
            c for c in chunk_batch if c.source_document.id not in all_failed_doc_ids
        ]
        if not chunk_batch:
            continue

        logger.debug("Embedding batch %s: %s chunks", batch_idx, len(chunk_batch))

        chunks_with_embeddings, embedding_failures = embed_chunks_with_failure_handling(
            chunks=chunk_batch,
            embedder=embedder,
            tenant_id=tenant_id,
            request_id=request_id,
        )
        all_embedding_failures.extend(embedding_failures)
        all_failed_doc_ids.update(_get_failed_doc_ids(embedding_failures))

        # Only keep successfully embedded chunks for non-failed docs.
        chunks_with_embeddings = [
            c
            for c in chunks_with_embeddings
            if c.source_document.id not in all_failed_doc_ids
        ]

        successful_chunk_ids.extend(
            (c.chunk_id, c.source_document.id) for c in chunks_with_embeddings
        )

        store.save(chunks_with_embeddings, batch_idx)
        del chunks_with_embeddings

    # Scrub earlier batches for docs that failed in later batches.
    if all_failed_doc_ids:
        store.scrub_failed_docs(all_failed_doc_ids)
        successful_chunk_ids = [
            (chunk_id, doc_id)
            for chunk_id, doc_id in successful_chunk_ids
            if doc_id not in all_failed_doc_ids
        ]

    return ChunkEmbeddingResult(
        successful_chunk_ids=successful_chunk_ids,
        connector_failures=all_embedding_failures,
    )


@contextmanager
def embed_and_stream(
    chunks: list[DocAwareChunk],
    embedder: IndexingEmbedder,
    tenant_id: str,
    request_id: str | None,
    attempt_id: int | None = None,
) -> Generator[tuple[ChunkEmbeddingResult, ChunkBatchStore], None, None]:
    """Embed chunks to disk and yield a ``(result, store)`` pair.

    The store owns the temp directory — files are cleaned up when the context
    manager exits.

    When ``attempt_id`` is provided, records the EMBEDDING stage timing for
    just the actual embedding call (which finishes before ``yield``). Doing
    this inside the context manager avoids the caller's ``with``-body work
    (vector-db writes, post_index, etc.) being included in the embedding
    measurement.

    Usage::

        with embed_and_stream(chunks, embedder, tenant_id, req_id) as (result, store):
            for chunk in store.stream():
                ...
    """
    with ChunkBatchStore() as store:
        wait_totals = embedder.embedding_model.wait_totals
        rate_limit_wait_start, provider_throttle_wait_start = wait_totals.snapshot()
        embed_start = time.monotonic()
        result = _embed_chunks_to_store(
            chunks=chunks,
            embedder=embedder,
            tenant_id=tenant_id,
            request_id=request_id,
            store=store,
        )
        # The store holds the chunks now. This frame lives for the whole
        # ``with`` body, so drop its reference and let the caller free them.
        del chunks
        embed_duration_ms = max(0, int((time.monotonic() - embed_start) * 1000))
        emit_stage_counter(
            attempt_id,
            "embed",
            {
                "embed_chunks": len(result.successful_chunk_ids),
                "embed_errors": len(result.connector_failures),
            },
            duration_ms=embed_duration_ms,
            tenant_id=tenant_id,
        )
        safe_record_single_event_if_set(
            IndexAttemptStage.EMBEDDING, attempt_id, embed_duration_ms
        )
        rate_limit_wait_end, provider_throttle_wait_end = wait_totals.snapshot()
        # Wait stages are recorded only for batches that waited.
        for stage, waited_seconds in (
            (
                IndexAttemptStage.EMBEDDING_RATE_LIMIT_WAIT,
                rate_limit_wait_end - rate_limit_wait_start,
            ),
            (
                IndexAttemptStage.EMBEDDING_PROVIDER_THROTTLE_WAIT,
                provider_throttle_wait_end - provider_throttle_wait_start,
            ),
        ):
            if waited_seconds > 0:
                safe_record_single_event_if_set(
                    stage, attempt_id, int(waited_seconds * 1000)
                )
        yield result, store


def get_docs_to_update(
    documents: list[Document],
    db_docs: list[DBDocument],
    ignore_timestamp_gate: bool = False,
    ignore_content_hash_gate: bool = False,
    access_owned_elsewhere: frozenset[str] = frozenset(),
) -> _DocsToUpdateResult:
    """Return the subset of documents that need to be re-indexed, plus their pre-computed hashes.

    Two-gate dedup:

    Permission changes bypass both gates so ACL updates persist, and so does a
    source type or size reported that differs from the stored one. The access of
    a document in `access_owned_elsewhere` is not compared: the upsert keeps the
    stored access of those rows, so a difference would re-index them every run.

    Gate 1 — timestamp skip (fast path):
      If the connector supplies doc_updated_at and it hasn't advanced past what we
      already indexed, skip immediately. No hash computation needed.
      Skipped when ignore_timestamp_gate=True (e.g. docprocessing, which relies on
      connectors to pre-filter by recency).

    Gate 2 — content hash skip (fallback):
      Applied when the timestamp has not advanced (absent or unchanged). Computes
      DocumentBase.content_hash() and compares it to the stored hash. If equal, skip.

      NOT applied when doc_updated_at is present and has advanced past what is stored —
      a timestamp advance is authoritative evidence of a change and must not be
      overridden (e.g. GDrive in-place image replacement: same image_file_id, but image
      bytes changed; hash would incorrectly say "skip").

      Also skipped when ignore_content_hash_gate=True: a FUTURE/secondary build
      must not consult the shared (PRESENT-only) hash, else writes cross-suppress.

    The returned doc_id_to_content_hash map contains hashes for all documents that
    will be indexed. These are persisted to the DB after successful vector DB writes
    so the next sync can use gate 2 without recomputing.
    """
    id_update_time_map = {
        doc.id: doc.doc_updated_at for doc in db_docs if doc.doc_updated_at
    }
    id_to_db_doc_map = {doc.id: doc for doc in db_docs}

    updatable_docs: list[Document] = []
    doc_id_to_content_hash: dict[str, str] = {}
    for doc in documents:
        db_doc = id_to_db_doc_map.get(doc.id)
        access_changed = bool(
            db_doc
            and doc.external_access is not None
            and doc.id not in access_owned_elsewhere
            and (
                doc.external_access.external_user_emails
                != set(db_doc.external_user_emails or [])
                or build_ext_group_names_for_storage(
                    doc.external_access.external_user_group_ids, doc.source
                )
                != set(db_doc.external_user_group_ids or [])
                or doc.external_access.is_public != db_doc.is_public
            )
        )
        # An unchanged timestamp and hash would otherwise skip a newly reported
        # type or size forever. A source that stops reporting forces nothing.
        source_info_changed = bool(
            db_doc
            and (
                (
                    doc.source_mime_type is not None
                    and doc.source_mime_type != db_doc.source_mime_type
                )
                or (
                    doc.source_size_bytes is not None
                    and doc.source_size_bytes != db_doc.source_size_bytes
                )
            )
        )
        timestamp_advanced = (
            doc.doc_updated_at is not None
            and doc.id in id_update_time_map
            and doc.doc_updated_at > id_update_time_map[doc.id]
        )

        # Gate 1: timestamp present and not advanced → skip without hashing
        if (
            not ignore_timestamp_gate
            and doc.doc_updated_at
            and doc.id in id_update_time_map
            and not timestamp_advanced
            and not access_changed
            and not source_info_changed
        ):
            continue

        # Gate 2: hash-based skip when the timestamp hasn't advanced.
        # A timestamp advance is authoritative evidence of a change — skip the hash
        # check so we never suppress a legitimate re-index (see docstring).
        content_hash = doc.content_hash()
        if not timestamp_advanced and not ignore_content_hash_gate:
            if (
                db_doc
                and db_doc.content_hash == content_hash
                and not access_changed
                and not source_info_changed
            ):
                logger.debug("Skipping document %r — content hash unchanged", doc.id)
                continue

        doc_id_to_content_hash[doc.id] = content_hash
        updatable_docs.append(doc)

    return _DocsToUpdateResult(updatable_docs, doc_id_to_content_hash)


def _dedupe_documents_by_id(documents: list[Document]) -> list[Document]:
    """Keep the first occurrence, as document upserts do."""
    documents_by_id: dict[str, Document] = {}
    for document in documents:
        documents_by_id.setdefault(document.id, document)
    return list(documents_by_id.values())


def index_doc_batch_with_handler(
    *,
    chunker: Chunker,
    embedder: IndexingEmbedder,
    document_index: DocumentIndex,
    document_batch: list[Document],
    request_id: str | None,
    tenant_id: str,
    adapter: IndexingBatchAdapter,
    ignore_time_skip: bool = False,
    index_to_secondary: bool = False,
    from_beginning: bool = False,
    enable_contextual_rag: bool = False,
    llm_enrichment_allowed: bool = True,
    image_summarization_llm: LLM | None = None,
    llm: LLM | None = None,
    force_update: bool = False,
    skip_document_row_writes: bool = False,
    skip_spreadsheet_content: bool = False,
    written_search_settings_id: int,
    stamp_content_hash: bool = True,
    on_indexable_batch: Callable[[], None] | None = None,
) -> IndexingPipelineResult:
    document_batch = _dedupe_documents_by_id(document_batch)
    # Documents whose prepare() committed before the batch raised. Their change
    # gates would now see nothing to do, so a retry of them forces the update.
    prepared: set[str] = set()

    def record_prepared(document_ids: set[str]) -> None:
        first_prepare = not prepared and bool(document_ids)
        prepared.update(document_ids)
        if first_prepare and on_indexable_batch is not None:
            try:
                on_indexable_batch()
            except Exception:
                logger.exception("Could not start indexing trace")

    def _index(
        documents: list[Document], force_update: bool
    ) -> IndexingPipelineResult | Exception:
        """Returns the exception instead of raising so the caller can retry per
        document. A stop signal still propagates."""
        try:
            return index_doc_batch(
                chunker=chunker,
                embedder=embedder,
                document_index=document_index,
                document_batch=documents,
                request_id=request_id,
                tenant_id=tenant_id,
                adapter=adapter,
                ignore_time_skip=ignore_time_skip,
                index_to_secondary=index_to_secondary,
                from_beginning=from_beginning,
                enable_contextual_rag=enable_contextual_rag,
                llm_enrichment_allowed=llm_enrichment_allowed,
                image_summarization_llm=image_summarization_llm,
                llm=llm,
                force_update=force_update,
                skip_document_row_writes=skip_document_row_writes,
                on_prepared=record_prepared,
                skip_spreadsheet_content=skip_spreadsheet_content,
                written_search_settings_id=written_search_settings_id,
                stamp_content_hash=stamp_content_hash,
            )
        except ConnectorStopSignal as e:
            logger.warning(
                "Connector stop signal detected in index_doc_batch_with_handler"
            )
            raise e
        except Exception as e:
            # Below error level so Sentry's logging integration ignores a batch
            # that may yet succeed per document. _failure_result reports it.
            logger.warning(
                "Indexing raised for %s: %s", [doc.id for doc in documents], e
            )
            return e

    def _failure_result(
        documents: list[Document], e: Exception
    ) -> IndexingPipelineResult:
        """The failure of every document in ``documents``. Only a failure that
        will not be retried reaches here, so this is where Sentry hears of it."""
        # don't log the batch directly, it's too much text
        logger.error(
            "Failed to index documents: %s", [doc.id for doc in documents], exc_info=e
        )
        with sentry_sdk.new_scope() as scope:
            scope.set_tag("stage", "indexing_pipeline")
            scope.set_tag("tenant_id", tenant_id)
            scope.set_tag("batch_size", str(len(documents)))
            scope.set_extra("document_ids", [doc.id for doc in documents])
            scope.fingerprint = ["indexing-pipeline-failure", type(e).__name__]
            sentry_sdk.capture_exception(e)
        return IndexingPipelineResult(
            new_docs=0,
            total_docs=len(documents),
            total_chunks=0,
            failures=[
                ConnectorFailure(
                    failed_document=DocumentFailure(
                        document_id=document.id,
                        document_link=(
                            document.sections[0].link if document.sections else None
                        ),
                    ),
                    failure_message=str(e),
                    exception=e,
                )
                for document in documents
            ],
        )

    batch_result: IndexingPipelineResult | Exception = _index(
        document_batch, force_update=force_update
    )
    if not isinstance(batch_result, Exception):
        return batch_result
    if len(document_batch) == 1 or isinstance(batch_result, DocumentPushFailure):
        return _failure_result(document_batch, batch_result)

    # One bad document raises for the whole batch, so retry each alone. Only
    # the documents the batch had prepared skip the change gates. The rest
    # were up to date and stay that way.
    results: list[IndexingPipelineResult] = []
    for document in document_batch:
        result: IndexingPipelineResult | Exception = _index(
            [document], force_update=force_update or document.id in prepared
        )
        if isinstance(result, Exception):
            result = _failure_result([document], result)
        results.append(result)
    return IndexingPipelineResult(
        new_docs=sum(r.new_docs for r in results),
        total_docs=sum(r.total_docs for r in results),
        total_chunks=sum(r.total_chunks for r in results),
        failures=[failure for r in results for failure in r.failures],
    )


def _promote_new_staged_files(
    documents: list[Document],
    previous_file_ids: dict[str, str],
    db_session: Session,
) -> None:
    """Queue STAGING → CONNECTOR origin flips for every new file_id in the batch.

    Intended to run immediately before `_upsert_documents_in_db` so the origin
    flip lands in the same commit as the `Document.file_id` write. Does not
    commit — the caller's next commit flushes these UPDATEs.
    """
    for doc in documents:
        new_file_id = doc.file_id
        if new_file_id is None or new_file_id == previous_file_ids.get(doc.id):
            continue
        promote_staged_file(db_session=db_session, file_id=new_file_id)


def _delete_replaced_files(
    documents: list[Document],
    previous_file_ids: dict[str, str],
    db_session: Session,
) -> None:
    """Best-effort blob deletes for file_ids replaced in this batch, except
    files that a connector still owns.

    Must run AFTER `Document.file_id` has been committed to the new
    file_id.
    """
    replaced = [
        old_file_id
        for doc in documents
        if (old_file_id := previous_file_ids.get(doc.id)) is not None
        and old_file_id != doc.file_id
    ]
    file_store = get_default_file_store()
    for old_file_id in without_connector_owned_files(db_session, replaced):
        try:
            file_store.delete_file(old_file_id, error_on_missing=False)
        except Exception:
            logger.exception("Failed to delete replaced file_id=%s.", old_file_id)


def index_doc_batch_prepare(
    documents: list[Document],
    index_attempt_metadata: IndexAttemptMetadata,
    db_session: Session,
    ignore_time_skip: bool = False,
    index_to_secondary: bool = False,
    force_update: bool = False,
    skip_document_row_writes: bool = False,
) -> DocumentBatchPrepareContext | None:
    """Sets up the documents in the relational DB (source of truth) for permissions, metadata, etc.
    This preceeds indexing it into the actual document index. `force_update`
    skips both change gates: a retry of a batch whose prepare already committed
    new readers would otherwise see nothing to do.

    `skip_document_row_writes` leaves the upsert below, its staged-file
    promotion and its replaced-blob deletes alone. ONLY for a caller that
    re-processes content it did not fetch and so has nothing newer to write -
    a connector path passing this would silently stop documents updating.
    `post_index` still writes the row's timestamps and chunk count, and chunk
    enrichment still reads the live rows, so chunks stay correct."""
    documents = sanitize_documents_for_postgres(documents)

    # Create a trimmed list of docs that don't have a newer updated at
    # Shortcuts the time-consuming flow on connector index retries
    document_ids: list[str] = [document.id for document in documents]
    db_docs: list[DBDocument] = get_documents_by_ids(
        db_session=db_session,
        document_ids=document_ids,
    )

    # Capture previous file_ids BEFORE any writes so we know what to reap.
    previous_file_ids: dict[str, str] = {
        db_doc.id: db_doc.file_id for db_doc in db_docs if db_doc.file_id is not None
    }

    # The upsert keeps OneDrive's access on rows a perm-synced OneDrive pair owns.
    access_owned_elsewhere = (
        frozenset(get_onedrive_permission_owned_doc_ids(db_session, document_ids))
        if documents and documents[0].source == DocumentSource.SHAREPOINT
        else frozenset()
    )
    updatable_docs, doc_id_to_content_hash = get_docs_to_update(
        documents=documents,
        db_docs=db_docs,
        ignore_timestamp_gate=ignore_time_skip or force_update,
        ignore_content_hash_gate=index_to_secondary or force_update,
        access_owned_elsewhere=access_owned_elsewhere,
    )
    if len(updatable_docs) != len(documents):
        updatable_doc_ids = [doc.id for doc in updatable_docs]
        skipped_doc_ids = [
            doc.id for doc in documents if doc.id not in updatable_doc_ids
        ]
        logger.info(
            "Skipping %s documents because they are up to date. Skipped doc IDs: %s",
            len(skipped_doc_ids),
            skipped_doc_ids,
        )

    # for all updatable docs, upsert into the DB
    # Does not include doc_updated_at which is also used to indicate a successful update
    if updatable_docs and not skip_document_row_writes:
        # Queue the STAGING → CONNECTOR origin flips BEFORE the Document upsert
        # so `upsert_documents`' commit flushes Document.file_id and the origin
        # flip atomically
        _promote_new_staged_files(
            documents=updatable_docs,
            previous_file_ids=previous_file_ids,
            db_session=db_session,
        )
        _upsert_documents_in_db(
            documents=updatable_docs,
            index_attempt_metadata=index_attempt_metadata,
            db_session=db_session,
        )
        # Blob deletes run only after Document.file_id is durable.
        _delete_replaced_files(
            documents=updatable_docs,
            previous_file_ids=previous_file_ids,
            db_session=db_session,
        )

    logger.info(
        "Upserted %s changed docs out of %s total docs into the DB",
        len(updatable_docs),
        len(documents),
    )

    # for all docs, upsert the document to cc pair relationship
    upsert_document_by_connector_credential_pair(
        db_session,
        index_attempt_metadata.connector_id,
        index_attempt_metadata.credential_id,
        document_ids,
    )

    # Link hierarchy nodes to documents for sources where pages can be both
    # hierarchy nodes AND documents (e.g., Notion, Confluence).
    # This must happen after documents are upserted due to FK constraint.
    if documents:
        link_hierarchy_nodes_to_documents(
            db_session=db_session,
            document_ids=document_ids,
            source=documents[0].source,
            commit=False,  # We'll commit with the rest of the transaction
        )

    # No docs to process because the batch is empty or every doc was already indexed
    if not updatable_docs:
        return None

    id_to_boost_map = {doc.id: doc.boost for doc in db_docs}
    return DocumentBatchPrepareContext(
        updatable_docs=updatable_docs,
        id_to_boost_map=id_to_boost_map,
        doc_id_to_content_hash=doc_id_to_content_hash,
    )


def skip_tabular_content(documents: list[Document]) -> list[Document]:
    """Replace each document's tabular sections with one placeholder text
    section, so a spreadsheet indexes as its title plus the placeholder. Other
    sections stay. Connectors already skip tabular content at extraction; this
    catches sections that still reach docprocessing (batches staged before
    SKIP_SPREADSHEET_CONTENT was set, or a connector that builds them itself).
    The result matches extraction, so both give the same content hash."""
    result: list[Document] = []
    for document in documents:
        if not any(isinstance(s, TabularSection) for s in document.sections):
            result.append(document)
            continue

        sections: list[TextSection | ImageSection | TabularSection] = []
        placeholder_added: bool = False
        for section in document.sections:
            if not isinstance(section, TabularSection):
                sections.append(section)
            elif not placeholder_added:
                sections.append(
                    TextSection(text=CONTENT_SKIPPED_PLACEHOLDER, link=section.link)
                )
                placeholder_added = True
        logger.info("Skipped tabular content of document %s", document.id)
        result.append(document.model_copy(update={"sections": sections}))
    return result


def filter_documents(
    document_batch: list[Document],
) -> tuple[list[Document], list[ConnectorFailure]]:
    documents: list[Document] = []
    failures: list[ConnectorFailure] = []
    total_chars_in_batch = 0
    skipped_too_long = []

    for document in document_batch:
        empty_contents = not any(
            isinstance(section, TextSection)
            and section.text is not None
            and section.text.strip()
            for section in document.sections
        )
        if (
            (not document.title or not document.title.strip())
            and not document.semantic_identifier.strip()
            and empty_contents
        ):
            # Skip documents that have neither title nor content
            # If the document doesn't have either, then there is no useful information in it
            # This is again verified later in the pipeline after chunking but at that point there should
            # already be no documents that are empty.
            logger.warning(
                "Skipping document with ID %s as it has neither title nor content.",
                document.id,
            )
            continue

        if document.title is not None and not document.title.strip() and empty_contents:
            # The title is explicitly empty ("" and not None) and the document is empty
            # so when building the chunk text representation, it will be empty and unuseable
            logger.warning(
                "Skipping document with ID %s as the chunks will be empty.", document.id
            )
            continue

        section_chars = sum(
            (
                len(section.text)
                if isinstance(section, TextSection) and section.text is not None
                else 0
            )
            for section in document.sections
        )
        doc_total_chars = (
            len(document.title or document.semantic_identifier) + section_chars
        )

        if MAX_DOCUMENT_CHARS and doc_total_chars > MAX_DOCUMENT_CHARS:
            # Skip documents that are too long, later on there are more memory intensive steps done on the text
            # and the container will run out of memory and crash. Several other checks are included upstream but
            # those are at the connector level so a catchall is still needed.
            # Assumption here is that files that are that long, are generated files and not the type users
            # generally care for.
            logger.warning(
                "Skipping document with ID %s as it is too long (%s chars, max=%s)",
                document.id,
                format(doc_total_chars, ","),
                format(MAX_DOCUMENT_CHARS, ","),
            )
            skipped_too_long.append((document.id, doc_total_chars))
            failures.append(
                ConnectorFailure(
                    failed_document=DocumentFailure(
                        document_id=document.id,
                        document_link=(
                            document.sections[0].link if document.sections else None
                        ),
                    ),
                    failure_message=(
                        f"Document '{document.semantic_identifier}' is too large to index "
                        f"({format(doc_total_chars, ',')} chars). "
                        f"The limit is {format(MAX_DOCUMENT_CHARS, ',')} chars "
                        f"(set by MAX_DOCUMENT_CHARS). "
                        "Split the document into smaller parts to index it."
                    ),
                )
            )
            continue

        total_chars_in_batch += doc_total_chars
        documents.append(document)

    # Log batch statistics for OOM debugging
    if documents:
        avg_chars = total_chars_in_batch / len(documents)
        # Get the source from the first document (all in batch should be same source)
        source = documents[0].source.value if documents[0].source else "unknown"
        logger.debug(
            "Document batch filter [%s]: %s docs kept, %s skipped (too long). Total chars: %s, Avg: %s chars/doc",
            source,
            len(documents),
            len(skipped_too_long),
            format(total_chars_in_batch, ","),
            format(avg_chars, ",.0f"),
        )
        if skipped_too_long:
            logger.warning(
                "Skipped oversized documents [%s]: %s", source, skipped_too_long[:5]
            )  # Log first 5

    return documents, failures


def _convert_documents_without_image_summaries(
    documents: list[Document],
) -> list[IndexingDocument]:
    return [
        IndexingDocument(
            **document.model_dump(),
            processed_sections=[
                (
                    Section(
                        type=section.type,
                        text="",
                        link=section.link,
                        image_file_id=section.image_file_id,
                        heading=section.heading,
                    )
                    if isinstance(section, ImageSection)
                    else section.model_copy()
                )
                for section in document.sections
            ],
        )
        for document in documents
    ]


def _system_llm_enrichment_is_allowed() -> bool:
    try:
        check_global_token_rate_limits()
    except OnyxError as error:
        if error.error_code != OnyxErrorCode.RATE_LIMITED:
            raise
        logger.warning(
            "Blocking indexing LLM enrichment at the global usage limit: %s",
            error.detail,
        )
        return False
    return True


def _partition_documents_blocked_by_llm_spend_limit(
    documents: list[Document],
    *,
    enable_contextual_rag: bool,
    enable_image_summarization: bool,
    llm_enrichment_allowed: bool,
) -> _LLMEnrichmentPartition:
    if llm_enrichment_allowed:
        return _LLMEnrichmentPartition(documents=documents, failures=[])

    allowed_documents: list[Document] = []
    failures: list[ConnectorFailure] = []
    for document in documents:
        blocked_enrichments: list[str] = []
        if enable_contextual_rag:
            blocked_enrichments.append(CONTEXTUAL_RAG_ENRICHMENT_NAME)
        if enable_image_summarization and any(
            section.type == SectionType.IMAGE for section in document.sections
        ):
            blocked_enrichments.append(IMAGE_SUMMARIZATION_ENRICHMENT_NAME)
        if not blocked_enrichments:
            allowed_documents.append(document)
            continue

        failures.append(
            ConnectorFailure(
                failed_document=DocumentFailure(
                    document_id=document.id,
                    document_link=next(
                        (section.link for section in document.sections if section.link),
                        None,
                    ),
                ),
                failure_message=LLM_ENRICHMENT_SPEND_LIMIT_FAILURE_MESSAGE.format(
                    enrichments=" and ".join(blocked_enrichments)
                ),
            )
        )

    return _LLMEnrichmentPartition(
        documents=allowed_documents,
        failures=failures,
    )


def _get_image_summarization_llm(
    documents: list[Document], enabled: bool
) -> LLM | None:
    has_image_section = any(
        section.type == SectionType.IMAGE
        for document in documents
        for section in document.sections
    )
    if not enabled or not has_image_section:
        return None

    llm = get_default_llm_with_vision()
    if llm is None:
        logger.warning(
            "Image analysis is enabled but no usable captioning model is "
            "available — images will not be summarized. Check the captioning "
            "model under Index Settings."
        )
    return llm


def _process_image_sections(
    documents: list[Document], llm: LLM | None
) -> list[IndexingDocument]:
    if llm is None:
        return _convert_documents_without_image_summaries(documents)

    indexed_documents: list[IndexingDocument] = []
    # Sections that need LLM summarization, paired with their image data.
    # Each Section is already placed in its document's processed_sections
    # list — we just fill in .text after the parallel run.
    pending: list[_PendingImageSummarization] = []
    file_store = get_default_file_store()

    for document in documents:
        processed_sections: list[Section] = []

        for section in document.sections:
            if not isinstance(section, ImageSection):
                # model_copy keeps the concrete section (incl. a TabularSection's
                # csv_file_id) intact; rebuilding as a base Section would drop it.
                processed_sections.append(section.model_copy())
                continue

            processed_section = Section(
                type=section.type,
                link=section.link,
                image_file_id=section.image_file_id,
                text="",
                heading=section.heading,
            )
            processed_sections.append(processed_section)

            try:
                file_record = file_store.read_file_record(file_id=section.image_file_id)
                if not file_record:
                    logger.warning(
                        "Image file %s not found in FileStore", section.image_file_id
                    )
                    processed_section.text = "[Image could not be processed]"
                    continue

                image_data = file_store.read_file(file_id=section.image_file_id).read()
                pending.append(
                    _PendingImageSummarization(
                        section=processed_section,
                        image_data=image_data,
                        context_name=file_record.display_name or "Image",
                    )
                )
            except Exception as e:
                logger.error("Error reading image section: %s", e)
                processed_section.text = "[Error processing image]"

        indexed_documents.append(
            IndexingDocument(
                **document.model_dump(), processed_sections=processed_sections
            )
        )

    # Summarize all images in parallel
    if pending:

        def _summarize(image_data: bytes, context_name: str) -> str:
            return (
                summarize_image_with_error_handling(
                    llm=llm, image_data=image_data, context_name=context_name
                )
                or "[Image could not be summarized]"
            )

        results = run_functions_tuples_in_parallel(
            [(_summarize, (p.image_data, p.context_name)) for p in pending],
            allow_failures=True,
            max_workers=MAX_IMAGE_WORKERS,
        )

        for p, result in zip(pending, results, strict=True):
            p.section.text = result or "[Error processing image]"

    return indexed_documents


def process_image_sections(documents: list[Document]) -> list[IndexingDocument]:
    """Convert document sections and summarize images when a vision LLM is available."""
    llm = _get_image_summarization_llm(
        documents, get_image_extraction_and_analysis_enabled()
    )
    return _process_image_sections(documents, llm)


def _summarize_document(doc_content: str, llm: LLM) -> str:
    """The LLM's summary of a document. A failed call raises so the document
    fails on its own after the per-document retry: Contextual Retrieval on
    never means documents silently indexed without it."""
    # The document changes on every call, so there is no prefix to cache.
    prompt_msg = UserMessage(
        content=DOCUMENT_SUMMARY_PROMPT.format(document=doc_content)
    )
    response = llm.invoke(
        GenerationRequest(
            messages=[prompt_msg],
            options=GenerationOptions(
                max_tokens=MAX_CONTEXT_TOKENS,
                reasoning_effort=CONTEXTUAL_RAG_REASONING_EFFORT,
            ),
        ),
        context=GenerationContext(
            flow=LLMFlow.CONTEXTUAL_RAG_DOC_SUMMARY,
            content_mode=TraceContentMode.METADATA_ONLY,
            total_timeout_s=CONTEXTUAL_RAG_LLM_TIMEOUT,
        ),
    )
    return response.text


def add_document_summaries(
    chunks_by_doc: list[DocAwareChunk],
    llm: LLM,
    tokenizer: BaseTokenizer,
    trunc_doc_tokens: int,
) -> list[int] | None:
    """
    Adds a document summary to a list of chunks from the same document.
    Returns the number of tokens in the document.
    """

    doc_tokens = []
    # this is value is the same for each chunk in the document; 0 indicates
    # There is not enough space for contextual RAG (the chunk content
    # and possibly metadata took up too much space)
    if chunks_by_doc[0].contextual_rag_reserved_tokens == 0:
        return None

    doc_tokens = tokenizer.encode(chunks_by_doc[0].source_document.get_text_content())
    doc_content = tokenizer_trim_middle(doc_tokens, trunc_doc_tokens, tokenizer)
    doc_summary = _summarize_document(doc_content, llm)

    for chunk in chunks_by_doc:
        chunk.doc_summary = doc_summary

    return doc_tokens


def add_chunk_summaries(
    chunks_by_doc: list[DocAwareChunk],
    llm: LLM,
    tokenizer: BaseTokenizer,
    trunc_doc_chunk_tokens: int,
    doc_tokens: list[int] | None,
) -> None:
    """
    Adds chunk summaries to the chunks grouped by document id.
    Chunk summaries look at the chunk as well as the entire document (or a summary,
    if the document is too long) and describe how the chunk relates to the document.
    """
    # all chunks within a document have the same contextual_rag_reserved_tokens
    if chunks_by_doc[0].contextual_rag_reserved_tokens == 0:
        return

    # use values computed in above doc summary section if available
    doc_tokens = doc_tokens or tokenizer.encode(
        chunks_by_doc[0].source_document.get_text_content()
    )
    doc_content = tokenizer_trim_middle(doc_tokens, trunc_doc_chunk_tokens, tokenizer)

    # only compute doc summary if needed
    doc_info = (
        doc_content
        if len(doc_tokens) <= MAX_TOKENS_FOR_FULL_INCLUSION
        else chunks_by_doc[0].doc_summary
    )
    if not doc_info:
        # This happens if the document is too long AND document summaries are turned off
        # In this case we compute a doc summary using the LLM
        doc_info = _summarize_document(doc_content, llm)

    from onyx.llm.prompt_cache.processor import cached_user_message

    context_prompt1 = CONTEXTUAL_RAG_PROMPT1.format(document=doc_info)

    def assign_context(chunk: DocAwareChunk) -> None:
        context_prompt2 = CONTEXTUAL_RAG_PROMPT2.format(chunk=chunk.content)
        # Apply prompt caching: cache the document context (prompt1), chunk content is the suffix
        processed_prompt = cached_user_message(
            llm.config, prefix=context_prompt1, suffix=context_prompt2
        )

        response = llm.invoke(
            GenerationRequest(
                messages=[processed_prompt],
                options=GenerationOptions(
                    max_tokens=MAX_CONTEXT_TOKENS,
                    reasoning_effort=CONTEXTUAL_RAG_REASONING_EFFORT,
                ),
            ),
            context=GenerationContext(
                flow=LLMFlow.CONTEXTUAL_RAG_CHUNK_CONTEXT,
                content_mode=TraceContentMode.METADATA_ONLY,
                total_timeout_s=CONTEXTUAL_RAG_LLM_TIMEOUT,
            ),
        )
        chunk.chunk_context = response.text

    # A failed call raises for the same reason as in _summarize_document.
    run_functions_tuples_in_parallel(
        functions_with_args=[(assign_context, (chunk,)) for chunk in chunks_by_doc],
        max_workers=MAX_CONTEXTUAL_RAG_WORKERS,
    )


def add_contextual_summaries(
    chunks: list[DocAwareChunk],
    llm: LLM,
    tokenizer: BaseTokenizer,
    chunk_token_limit: int,
) -> list[DocAwareChunk]:
    """
    Adds Document summary and chunk-within-document context to the chunks
    based on which environment variables are set.
    """
    doc2chunks = defaultdict(list)
    for chunk in chunks:
        doc2chunks[chunk.source_document.id].append(chunk)

    # The number of tokens allowed for the document when computing a document summary
    trunc_doc_summary_tokens = llm.config.max_input_tokens - len(
        tokenizer.encode(DOCUMENT_SUMMARY_PROMPT)
    )

    prompt_tokens = len(
        tokenizer.encode(CONTEXTUAL_RAG_PROMPT1 + CONTEXTUAL_RAG_PROMPT2)
    )
    # The number of tokens allowed for the document when computing a
    # "chunk in context of document" summary
    trunc_doc_chunk_tokens = (
        llm.config.max_input_tokens - prompt_tokens - chunk_token_limit
    )
    for chunks_by_doc in doc2chunks.values():
        doc_tokens = None
        if USE_DOCUMENT_SUMMARY:
            doc_tokens = add_document_summaries(
                chunks_by_doc, llm, tokenizer, trunc_doc_summary_tokens
            )

        if USE_CHUNK_SUMMARY:
            add_chunk_summaries(
                chunks_by_doc, llm, tokenizer, trunc_doc_chunk_tokens, doc_tokens
            )

    return chunks


def _verify_indexing_completeness(
    insertion_records: list[DocumentInsertionRecord],
    write_failures: list[ConnectorFailure],
    embedding_failed_doc_ids: set[str],
    updatable_ids: list[str],
    document_index_name: str,
) -> None:
    """Verify that every updatable document was either indexed or reported as failed."""
    all_returned_doc_ids = (
        {r.document_id for r in insertion_records}
        | {f.failed_document.document_id for f in write_failures if f.failed_document}
        | embedding_failed_doc_ids
    )
    if all_returned_doc_ids != set(updatable_ids):
        raise RuntimeError(
            f"Some documents were not successfully indexed. "
            f"Updatable IDs: {updatable_ids}, "
            f"Returned IDs: {all_returned_doc_ids}. "
            f"This should never happen. "
            f"This occured for document index {document_index_name}"
        )


def _apply_document_ingestion_hook(
    documents: list[Document],
) -> list[Document]:
    """Apply the Document Ingestion hook to each document in the batch.

    - HookSkipped / HookSoftFailed → document passes through unchanged.
    - Response with sections=None → document is dropped (logged).
    - Response with sections → document sections are replaced with the hook's output.

    Opens its own short-lived session so the caller holds no connection during
    this call.
    """

    def _build_payload(doc: Document) -> DocumentIngestionPayload:
        return DocumentIngestionPayload(
            document_id=doc.id or "",
            title=doc.title,
            semantic_identifier=doc.semantic_identifier,
            source=doc.source.value if doc.source is not None else "",
            sections=[
                DocumentIngestionSection(
                    text=s.text if isinstance(s, TextSection) else None,
                    link=s.link,
                    image_file_id=(
                        s.image_file_id if isinstance(s, ImageSection) else None
                    ),
                )
                for s in doc.sections
            ],
            metadata={
                k: v if isinstance(v, list) else [v] for k, v in doc.metadata.items()
            },
            doc_updated_at=(
                doc.doc_updated_at.isoformat() if doc.doc_updated_at else None
            ),
            primary_owners=(
                [
                    DocumentIngestionOwner(
                        display_name=o.get_semantic_name() or None,
                        email=o.email,
                    )
                    for o in doc.primary_owners
                ]
                if doc.primary_owners
                else None
            ),
            secondary_owners=(
                [
                    DocumentIngestionOwner(
                        display_name=o.get_semantic_name() or None,
                        email=o.email,
                    )
                    for o in doc.secondary_owners
                ]
                if doc.secondary_owners
                else None
            ),
        )

    def _apply_result(
        doc: Document,
        hook_result: DocumentIngestionResponse | HookSkipped | HookSoftFailed,
    ) -> Document | None:
        """Return the modified doc, original doc (skip/soft-fail), or None (drop)."""
        if isinstance(hook_result, (HookSkipped, HookSoftFailed)):
            return doc
        if not hook_result.sections:
            reason = hook_result.rejection_reason or "Document rejected by hook"
            logger.info(
                "Document ingestion hook dropped document doc_id=%r: %s", doc.id, reason
            )
            return None
        new_sections: list[TextSection | ImageSection] = []
        for s in hook_result.sections:
            if s.image_file_id is not None:
                new_sections.append(
                    ImageSection(image_file_id=s.image_file_id, link=s.link)
                )
            elif s.text is not None:
                new_sections.append(TextSection(text=s.text, link=s.link))
            else:
                logger.warning(
                    "Document ingestion hook returned a section with neither text nor image_file_id for doc_id=%r — skipping section.",
                    doc.id,
                )
        if not new_sections:
            logger.info(
                "Document ingestion hook produced no valid sections for doc_id=%r — dropping document.",
                doc.id,
            )
            return None
        return doc.model_copy(update={"sections": new_sections})

    if not documents:
        return documents

    with get_session_with_current_tenant() as db_session:
        # Run the hook for the first document. If it returns HookSkipped the hook
        # is not configured — skip the remaining N-1 DB lookups.
        first_doc = documents[0]
        first_payload = _build_payload(first_doc).model_dump()
        first_hook_result = execute_hook(
            db_session=db_session,
            hook_point=HookPoint.DOCUMENT_INGESTION,
            payload=first_payload,
            response_type=DocumentIngestionResponse,
        )
        if isinstance(first_hook_result, HookSkipped):
            return documents

        result: list[Document] = []
        first_applied = _apply_result(first_doc, first_hook_result)
        if first_applied is not None:
            result.append(first_applied)

        for doc in documents[1:]:
            payload = _build_payload(doc).model_dump()
            hook_result = execute_hook(
                db_session=db_session,
                hook_point=HookPoint.DOCUMENT_INGESTION,
                payload=payload,
                response_type=DocumentIngestionResponse,
            )
            applied = _apply_result(doc, hook_result)
            if applied is not None:
                result.append(applied)

    return result


def _maybe_push_documents(
    adapter: IndexingBatchAdapter,
    filtered_documents: list[Document],
    insertion_records: list[DocumentInsertionRecord],
    from_beginning: bool = False,
) -> None:
    """Push each successfully indexed public document to an external sink:
    the config-driven endpoint (all editions, from DOCUMENT_PUSH_ENDPOINT_URL)
    when set, otherwise the DOCUMENT_PUSH hook (EE, from the hook table).

    Single-tenant only — multi-tenant deployments would mix documents from
    different organizations into a shared external destination.
    Does not fire during initial indexing (from_beginning=True).
    """
    if from_beginning:
        return

    if MULTI_TENANT:
        return

    if adapter.connector_id is None or adapter.credential_id is None:
        return

    successfully_indexed = {r.document_id for r in insertion_records}
    if not successfully_indexed:
        return

    with get_session_with_current_tenant() as db_session:
        cc_pair = get_connector_credential_pair(
            db_session, adapter.connector_id, adapter.credential_id
        )
        if cc_pair is None or cc_pair.access_type != AccessType.PUBLIC:
            return

        # Either/or: the config-driven endpoint wins when set — checked first
        # since it is a cached local read, while the hook path does a DB
        # lookup per document.
        use_config_push = get_document_push_config() is not None

        doc_map = {doc.id: doc for doc in filtered_documents}
        for doc_id in successfully_indexed:
            doc = doc_map.get(doc_id)
            if doc is None:
                continue
            content = " ".join(
                s.text for s in doc.sections if isinstance(s, TextSection) and s.text
            )
            payload = DocumentPushPayload(
                document_id=doc_id,
                title=doc.title or doc.semantic_identifier,
                content=content,
                source=str(doc.source.value) if doc.source else "unknown",
                url=next(
                    (
                        s.link
                        for s in doc.sections
                        if isinstance(s, TextSection) and s.link
                    ),
                    None,
                ),
                doc_updated_at=(
                    doc.doc_updated_at.isoformat() if doc.doc_updated_at else None
                ),
                metadata={
                    k: v if isinstance(v, list) else [v]
                    for k, v in (doc.metadata or {}).items()
                },
            )
            if use_config_push:
                push_document_via_config(payload)
            else:
                execute_hook(
                    db_session=db_session,
                    hook_point=HookPoint.DOCUMENT_PUSH,
                    payload=payload.model_dump(),
                    response_type=DocumentPushResponse,
                )


def _written_settings_are_present(
    db_session: Session, written_search_settings_id: int
) -> bool:
    """Whether the settings a batch wrote into are PRESENT, read under a share lock
    held until the batch commits, so a swap cannot flip them in between."""
    written = lock_search_settings_for_share(db_session, written_search_settings_id)
    return written is not None and written.status == IndexModelStatus.PRESENT


@log_function_time(debug_only=True)
def index_doc_batch(
    *,
    document_batch: list[Document],
    chunker: Chunker,
    embedder: IndexingEmbedder,
    document_index: DocumentIndex,
    request_id: str | None,
    tenant_id: str,
    adapter: IndexingBatchAdapter,
    enable_contextual_rag: bool = False,
    llm_enrichment_allowed: bool = True,
    image_summarization_llm: LLM | None = None,
    llm: LLM | None = None,
    force_update: bool = False,
    skip_document_row_writes: bool = False,
    on_prepared: Callable[[set[str]], None] | None = None,
    ignore_time_skip: bool = False,
    index_to_secondary: bool = False,
    from_beginning: bool = False,
    filter_fnc: Callable[
        [list[Document]], tuple[list[Document], list[ConnectorFailure]]
    ] = filter_documents,
    skip_spreadsheet_content: bool = False,
    written_search_settings_id: int,
    stamp_content_hash: bool = True,
) -> IndexingPipelineResult:
    """End-to-end indexing for a pre-batched set of documents."""
    """Takes different pieces of the indexing pipeline and applies it to a batch of documents
    Note that the documents should already be batched at this point so that it does not inflate the
    memory requirements

    Returns a tuple where the first element is the number of new docs and the
    second element is the number of chunks."""

    document_batch = _dedupe_documents_by_id(document_batch)

    # Log connector info for debugging OOM issues
    logger.debug(
        "Starting index_doc_batch: connector_id=%s, credential_id=%s, tenant_id=%s, num_docs=%s",
        adapter.connector_id,
        adapter.credential_id,
        tenant_id,
        len(document_batch),
    )

    attempt = adapter.index_attempt_metadata
    attempt_id = attempt.attempt_id if attempt else None

    if skip_spreadsheet_content:
        document_batch = skip_tabular_content(document_batch)
    filtered_documents, filter_failures = filter_fnc(document_batch)
    filtered_documents = _apply_document_ingestion_hook(filtered_documents)
    with time_stage_if_set(IndexAttemptStage.DOC_DB_PREPARE, attempt_id):
        context = adapter.prepare(
            filtered_documents,
            ignore_time_skip,
            index_to_secondary,
            force_update,
            skip_document_row_writes,
        )
    if not context:
        result = IndexingPipelineResult.empty(len(filtered_documents))
        result.failures.extend(filter_failures)
        return result
    if on_prepared is not None:
        on_prepared({document.id for document in context.updatable_docs})

    enrichment_partition = _partition_documents_blocked_by_llm_spend_limit(
        context.updatable_docs,
        enable_contextual_rag=enable_contextual_rag,
        enable_image_summarization=image_summarization_llm is not None,
        llm_enrichment_allowed=llm_enrichment_allowed,
    )
    enrichment_failed_doc_ids = _get_failed_doc_ids(enrichment_partition.failures)
    context.updatable_docs = enrichment_partition.documents
    if not context.updatable_docs:
        return IndexingPipelineResult(
            new_docs=0,
            total_docs=len(filtered_documents),
            total_chunks=0,
            failures=filter_failures + enrichment_partition.failures,
        )

    # Convert documents to IndexingDocument objects with processed section.
    # Only record IMAGE_PROCESSING when there's actually image work to do --
    # otherwise the average/stddev gets polluted with no-op zero events.
    has_image_section = any(
        section.type == SectionType.IMAGE
        for document in context.updatable_docs
        for section in document.sections
    )
    if has_image_section:
        with time_stage_if_set(IndexAttemptStage.IMAGE_PROCESSING, attempt_id):
            context.indexable_docs = _process_image_sections(
                context.updatable_docs, image_summarization_llm
            )
    else:
        context.indexable_docs = _process_image_sections(
            context.updatable_docs, image_summarization_llm
        )

    doc_descriptors = [
        {
            "doc_id": doc.id,
            "doc_length": doc.get_total_char_length(),
        }
        for doc in context.indexable_docs
    ]
    logger.debug("Starting indexing process for documents: %s", doc_descriptors)

    logger.debug("Starting chunking")
    # NOTE: no special handling for failures here, since the chunker is not
    # a common source of failure for the indexing pipeline
    with time_stage_if_set(IndexAttemptStage.CHUNKING, attempt_id):
        chunks: list[DocAwareChunk] = chunker.chunk(context.indexable_docs)
    llm_tokenizer: BaseTokenizer | None = None

    # contextual RAG
    if enable_contextual_rag and llm_enrichment_allowed:
        if llm is None:
            raise ValueError("Contextual RAG requires a language model client")
        llm_tokenizer = get_tokenizer(
            model_name=llm.config.model_name,
            provider_type=llm.config.model_provider,
        )

        # Because the chunker's tokens are different from the LLM's tokens,
        # We add a fudge factor to ensure we truncate prompts to the LLM's token limit
        with time_stage_if_set(IndexAttemptStage.CONTEXTUAL_RAG, attempt_id):
            chunks = add_contextual_summaries(
                chunks=chunks,
                llm=llm,
                tokenizer=llm_tokenizer,
                chunk_token_limit=chunker.chunk_token_limit * 2,
            )

    logger.debug("Starting embedding")
    # ``embed_and_stream`` records EMBEDDING internally so the timer captures
    # only the actual embedding work (which finishes before ``yield``), not
    # the surrounding vector-db write loop in the ``with`` body.
    with embed_and_stream(
        chunks, embedder, tenant_id, request_id, attempt_id=attempt_id
    ) as (
        embedding_result,
        chunk_store,
    ):
        updatable_ids = [doc.id for doc in context.updatable_docs]
        updatable_chunk_data = [
            UpdatableChunkData(
                chunk_id=chunk_id,
                document_id=document_id,
                boost_score=1.0,
            )
            for chunk_id, document_id in embedding_result.successful_chunk_ids
        ]

        embedding_failed_doc_ids = _get_failed_doc_ids(
            embedding_result.connector_failures
        )

        # Filter to only successfully embedded chunks so
        # doc_id_to_new_chunk_cnt reflects what's actually written to the
        # document index.
        embedded_chunks = [
            c for c in chunks if c.source_document.id not in embedding_failed_doc_ids
        ]

        # Keeps other writers of these documents out until the batch is
        # done. Not needed until here, since this is when the actual race
        # condition with vector db can occur. The reads before the write and
        # the updates after it each run in their own transaction, so none is
        # open while the document index is written.
        with adapter.lock_context(context.updatable_docs) as open_transaction:
            with open_transaction() as db_session:
                enricher = adapter.prepare_enrichment(
                    context=context,
                    tenant_id=tenant_id,
                    chunks=embedded_chunks,
                    db_session=db_session,
                )
            # The write reads the chunks back from the store, one batch file
            # at a time. Free the full list before it starts.
            del chunks, embedded_chunks

            doc_id_to_chunk_cnt_diff: dict[str, IndexingMetadata.ChunkCounts] = {}
            prev_and_new_doc_id_set = set(
                enricher.doc_id_to_previous_chunk_cnt.keys()
            ) | set(enricher.doc_id_to_new_chunk_cnt.keys())
            for doc_id in prev_and_new_doc_id_set:
                doc_id_to_chunk_cnt_diff[doc_id] = IndexingMetadata.ChunkCounts(
                    old_chunk_cnt=enricher.doc_id_to_previous_chunk_cnt.get(doc_id, 0),
                    new_chunk_cnt=enricher.doc_id_to_new_chunk_cnt.get(doc_id, 0),
                )
            indexing_metadata = IndexingMetadata(
                doc_id_to_chunk_cnt_diff=doc_id_to_chunk_cnt_diff,
            )

            def _enriched_stream() -> Iterator[DocMetadataAwareIndexChunk]:
                for chunk in chunk_store.stream():
                    yield enricher.enrich_chunk(chunk, 1.0)

            vector_db_write_start = time.monotonic()
            insertion_records, write_failures = write_chunks_to_vector_db_with_backoff(
                document_index=document_index,
                make_chunks=_enriched_stream,
                indexing_metadata=indexing_metadata,
                tenant_id=tenant_id,
            )
            vector_db_write_ms = max(
                0, int((time.monotonic() - vector_db_write_start) * 1000)
            )

            _verify_indexing_completeness(
                insertion_records=insertion_records,
                write_failures=write_failures,
                embedding_failed_doc_ids=embedding_failed_doc_ids,
                updatable_ids=updatable_ids,
                document_index_name=document_index.__class__.__name__,
            )

            safe_record_single_event_if_set(
                IndexAttemptStage.VECTOR_DB_WRITE, attempt_id, vector_db_write_ms
            )

            failed_document_ids = embedding_failed_doc_ids | _get_failed_doc_ids(
                write_failures
            )
            # Work outside Postgres, such as file-store writes, with no
            # transaction open.
            adapter.after_index_write(
                context=context,
                enrichment=enricher,
                index_to_secondary=index_to_secondary,
                failed_document_ids=failed_document_ids,
            )

            with open_transaction() as db_session:
                with time_stage_if_set(
                    IndexAttemptStage.POST_INDEX_DB_UPDATE, attempt_id
                ):
                    adapter.post_index(
                        context=context,
                        updatable_chunk_data=updatable_chunk_data,
                        filtered_documents=[
                            document
                            for document in filtered_documents
                            if document.id not in enrichment_failed_doc_ids
                        ],
                        enrichment=enricher,
                        db_session=db_session,
                        index_to_secondary=index_to_secondary,
                        failed_document_ids=failed_document_ids,
                    )

                # Persist content hash only for documents confirmed written to the
                # vector DB. Doing this here (after the write) prevents a failed
                # index from storing a hash that would permanently skip the document
                # on the next sync. Hashes were pre-computed in get_docs_to_update.
                # The hash describes what the PRESENT index holds, so it is stamped
                # only when the settings this batch wrote into are still PRESENT at
                # commit. The share lock makes a swap wait for this batch; a batch
                # that lands after the swap wrote into a retired index and must not
                # make the next poll skip the document. A FUTURE write therefore
                # never stamps, unless the swap promoted its index meanwhile.
                successfully_indexed_ids = {r.document_id for r in insertion_records}
                if stamp_content_hash and _written_settings_are_present(
                    db_session, written_search_settings_id
                ):
                    update_docs_content_hash__no_commit(
                        ids_to_new_hash={
                            doc_id: context.doc_id_to_content_hash[doc_id]
                            for doc_id in successfully_indexed_ids
                            if doc_id in context.doc_id_to_content_hash
                        },
                        db_session=db_session,
                    )
                # Same two reasons as the hash: a FUTURE stamp would hide a failed
                # PRESENT write from the next poll, and a failed write must differ
                # from the row. A re-chunk that skips row writes fetched no type or size.
                if not index_to_secondary and not skip_document_row_writes:
                    update_docs_source_info__no_commit(
                        ids_to_source_info={
                            doc.id: (doc.source_mime_type, doc.source_size_bytes)
                            for doc in context.updatable_docs
                            if doc.id in successfully_indexed_ids
                        },
                        db_session=db_session,
                    )

    try:
        _maybe_push_documents(
            adapter=adapter,
            filtered_documents=filtered_documents,
            insertion_records=insertion_records,
            from_beginning=from_beginning,
        )
    except Exception as e:
        raise DocumentPushFailure(str(e)) from e

    return IndexingPipelineResult(
        new_docs=sum(1 for r in insertion_records if not r.already_existed),
        total_docs=len(filtered_documents),
        total_chunks=len(embedding_result.successful_chunk_ids),
        failures=write_failures
        + embedding_result.connector_failures
        + enrichment_partition.failures
        + filter_failures,
    )


def run_indexing_pipeline(
    *,
    document_batch: list[Document],
    embedder: IndexingEmbedder,
    document_index: DocumentIndex,
    db_session: Session | None = None,
    tenant_id: str,
    adapter: IndexingBatchAdapter,
    chunker: Chunker | None = None,
    ignore_time_skip: bool = False,
    index_to_secondary: bool = False,
    from_beginning: bool = False,
    force_update: bool = False,
    skip_document_row_writes: bool = False,
    skip_spreadsheet_content: bool = False,
    written_search_settings_id: int,
    stamp_content_hash: bool = True,
) -> IndexingPipelineResult:
    """Builds a pipeline which takes in a list (batch) of docs and indexes them.

    index_to_secondary disables the content-hash gate for FUTURE writes so the
    PRESENT index's hash does not suppress them.

    written_search_settings_id is the id of the search settings whose index
    `document_index` writes into, as the caller resolved it when the batch
    started (never a fresh lookup: a batch can straddle a swap). Chunking and
    enrichment use that row's configuration, and the content hash is stamped
    only if those settings are still PRESENT when the batch commits; stamp_content_hash=False skips the stamp outright (a targeted
    re-index whose FUTURE twin may fail must leave the row's hash alone).

    force_update bypasses both change gates. Needed when the document is
    unchanged at the source but must be re-chunked anyway (see
    run_tabular_rechunk): a tabular document's content_hash never moves,
    because content_hash() ignores TabularSections.

    skip_spreadsheet_content indexes each tabular file as its title plus a
    placeholder (see skip_tabular_content). Only connector indexing sets it:
    user files and the ingestion API need the content they were given.
    """
    # Chunking and enrichment follow the settings whose index is written, not
    # whichever row is PRESENT or FUTURE at this moment.
    if db_session is not None:
        search_settings = get_search_settings_by_id(
            db_session, written_search_settings_id
        )
    else:
        with get_session_with_current_tenant() as _sess:
            search_settings = get_search_settings_by_id(
                _sess, written_search_settings_id
            )
    if search_settings is None:
        raise RuntimeError(f"Search settings {written_search_settings_id} not found")

    multipass_config = get_multipass_config(search_settings)

    contextual_rag_configured = (
        search_settings.enable_contextual_rag or ENABLE_CONTEXTUAL_RAG
    )
    image_summarization_llm = _get_image_summarization_llm(
        document_batch, get_image_extraction_and_analysis_enabled()
    )
    image_summarization_configured = image_summarization_llm is not None
    llm_enrichment_configured = (
        contextual_rag_configured or image_summarization_configured
    )
    llm_enrichment_allowed = (
        not llm_enrichment_configured or _system_llm_enrichment_is_allowed()
    )
    llm = None
    if contextual_rag_configured and llm_enrichment_allowed:
        llm = get_contextual_rag_llm_for_search_settings(search_settings)

    chunker = chunker or Chunker(
        tokenizer=embedder.embedding_model.tokenizer,
        enable_multipass=multipass_config.multipass_indexing,
        enable_large_chunks=multipass_config.enable_large_chunks,
        enable_contextual_rag=contextual_rag_configured and llm_enrichment_allowed,
        # after every doc, update status in case there are a bunch of really long docs
    )

    attempt = adapter.index_attempt_metadata
    with ExitStack() as trace_scope:

        def start_enrichment_trace() -> None:
            metadata = {"tenant_id": tenant_id}
            if attempt:
                metadata.update(
                    attempt.model_dump(
                        include={
                            "request_id",
                            "attempt_id",
                            "batch_num",
                            "connector_id",
                        },
                        exclude_none=True,
                    )
                )
            trace_scope.enter_context(
                ensure_trace(
                    INDEXING_PIPELINE_TRACE_NAME,
                    metadata=metadata,
                    content_mode=TraceContentMode.METADATA_ONLY,
                )
            )

        return index_doc_batch_with_handler(
            chunker=chunker,
            embedder=embedder,
            document_index=document_index,
            document_batch=document_batch,
            request_id=attempt.request_id if attempt else None,
            on_indexable_batch=start_enrichment_trace
            if llm_enrichment_configured
            else None,
            tenant_id=tenant_id,
            adapter=adapter,
            enable_contextual_rag=contextual_rag_configured,
            llm_enrichment_allowed=llm_enrichment_allowed,
            image_summarization_llm=image_summarization_llm,
            llm=llm,
            ignore_time_skip=ignore_time_skip,
            index_to_secondary=index_to_secondary,
            from_beginning=from_beginning,
            force_update=force_update,
            skip_document_row_writes=skip_document_row_writes,
            skip_spreadsheet_content=skip_spreadsheet_content,
            written_search_settings_id=written_search_settings_id,
            stamp_content_hash=stamp_content_hash,
        )
