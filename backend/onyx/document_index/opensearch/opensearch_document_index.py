import contextvars
import json
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from opensearchpy.helpers.errors import BulkIndexError

from onyx.access.models import DocumentAccess
from onyx.cache.locks import cache_shared_lock
from onyx.configs.app_configs import (
    MAX_CHUNKS_PER_DOC_BATCH,
    OPENSEARCH_EXPLAIN_ENABLED,
    VERIFY_CREATE_OPENSEARCH_INDEX_ON_INIT_MT,
)
from onyx.configs.constants import PUBLIC_DOC_PAT, OnyxRedisLocks
from onyx.connectors.cross_connector_utils.miscellaneous_utils import (
    get_experts_stores_representations,
)
from onyx.connectors.models import convert_metadata_list_of_strings_to_dict
from onyx.context.search.enums import QueryType
from onyx.context.search.models import (
    CCPairAccessMode,
    IndexFilters,
    InferenceChunk,
    InferenceChunkUncleaned,
)
from onyx.db.enums import VectorQuantization
from onyx.db.models import DocumentSource
from onyx.document_index.chunk_content_enrichment import (
    cleanup_content_for_chunks,
    generate_enriched_content_for_chunk_text,
)
from onyx.document_index.interfaces import (
    ContentMatchCount,
    ContentMatchDateField,
    ContentMatchKey,
    ContentMatchRequest,
    DocumentIndex,
    DocumentInsertionRecord,
    DocumentSectionRequest,
    IndexingMetadata,
    KeywordTermCounts,
    MetadataUpdateRequest,
    SecondaryIndexDocumentMissingError,
    TenantState,
)
from onyx.document_index.opensearch.client import (
    SEARCH_TIMEOUT_ERRORS,
    OpenSearchClient,
    OpenSearchDocumentMissingError,
    OpenSearchIndexClient,
    OpenSearchIndexWriteBlockedError,
    SearchHit,
    is_cluster_block_error,
)
from onyx.document_index.opensearch.cluster_settings import OPENSEARCH_CLUSTER_SETTINGS
from onyx.document_index.opensearch.constants import (
    DEFAULT_MAX_CHUNK_SIZE,
    DEFAULT_OPENSEARCH_MAX_RESULT_WINDOW,
    OpenSearchSearchType,
)
from onyx.document_index.opensearch.schema import (
    ACCESS_CONTROL_LIST_FIELD_NAME,
    CC_PAIR_IDS_FIELD_NAME,
    CONTENT_FIELD_NAME,
    CONTENT_VECTOR_FIELD_NAME,
    CREATED_AT_FIELD_NAME,
    DOCUMENT_SETS_FIELD_NAME,
    GLOBAL_BOOST_FIELD_NAME,
    HIDDEN_FIELD_NAME,
    PERSONAS_FIELD_NAME,
    PUBLIC_FIELD_NAME,
    SOURCE_TYPE_FIELD_NAME,
    USER_PROJECTS_FIELD_NAME,
    DocumentChunk,
    DocumentChunkWithoutVectors,
    DocumentSchema,
    get_opensearch_doc_chunk_id,
)
from onyx.document_index.opensearch.search import (
    CONTENT_MATCH_DATE_FIELD_NAMES,
    DocumentQuery,
    get_min_max_normalization_pipeline_name_and_config,
    get_normalization_pipeline_name_and_config,
    get_zscore_normalization_pipeline_name_and_config,
)
from onyx.indexing.models import DocMetadataAwareIndexChunk
from onyx.natural_language_processing.english_stopwords import strip_stopwords
from onyx.utils.datetime import datetime_to_utc
from onyx.utils.logger import setup_logger
from onyx.utils.text_processing import remove_invalid_unicode_chars
from shared_configs.configs import MULTI_TENANT
from shared_configs.model_server_models import Embedding

logger = setup_logger(__name__)


VERIFY_INDEX_LOCK_TTL_S = 60
VERIFY_INDEX_LOCK_BLOCKING_TIMEOUT_S = 60

# Batch size for the orphan sweep's delete-by-query terms filter — well under the
# OpenSearch terms cap (65536) so a large mid-port purge can't build an oversized query.
_PORT_ORPHAN_DELETE_BATCH_SIZE = 1000

# Chunk keys per source fetch of a keys-only hybrid search. Each key adds four
# clauses, so a fetch stays well under indices.query.bool.max_clause_count
# (1024 on Cloud).
_MAX_CHUNK_KEYS_PER_FETCH = 100

# Distinct document IDs per page of a content count.
_CONTENT_COUNT_PAGE_SIZE = 1000

# Chunk IDs logged per direction when the cc-pair access shadow comparison
# finds a disagreement.
CC_PAIR_ACCESS_SHADOW_SAMPLE_SIZE = 5
CC_PAIR_ACCESS_SHADOW_QUERY_TIMEOUT_S = 2
# Shadow comparisons run off the request thread. When all workers are busy, a
# comparison is skipped rather than queued.
_CC_PAIR_ACCESS_SHADOW_MAX_IN_FLIGHT = 4
_cc_pair_access_shadow_executor = ThreadPoolExecutor(
    max_workers=_CC_PAIR_ACCESS_SHADOW_MAX_IN_FLIGHT,
    thread_name_prefix="cc_pair_access_shadow",
)
_cc_pair_access_shadow_slots = threading.BoundedSemaphore(
    _CC_PAIR_ACCESS_SHADOW_MAX_IN_FLIGHT
)


def _submit_cc_pair_access_shadow_check(check: Callable[[], None]) -> None:
    if not _cc_pair_access_shadow_slots.acquire(blocking=False):
        return

    def _run() -> None:
        try:
            check()
        finally:
            _cc_pair_access_shadow_slots.release()

    try:
        _cc_pair_access_shadow_executor.submit(contextvars.copy_context().run, _run)
    except Exception:
        _cc_pair_access_shadow_slots.release()
        raise


# Per-process cache of indices we've already verified/created/applied the
# mapping for. Used for the multi-tenant cloud codepath, which attempts to
# verify or create an index on DocumentIndex init since that deployment mode
# does not run setup on application start. This attempt can be expensive, and it
# only needs to happen at most once per process lifetime, since any changes to
# an index should always be correlated with a redeploy.
_verified_index_names_for_current_process: set[str] = set()


def generate_opensearch_filtered_access_control_list(
    access: DocumentAccess,
) -> list[str]:
    """Generates an access control list with PUBLIC_DOC_PAT removed.

    In the OpenSearch schema this is represented by PUBLIC_FIELD_NAME.
    """
    access_control_list = access.to_acl()
    access_control_list.discard(PUBLIC_DOC_PAT)
    return list(access_control_list)


def set_cluster_state(client: OpenSearchClient) -> None:
    if not client.put_cluster_settings(settings=OPENSEARCH_CLUSTER_SETTINGS):
        logger.error(
            "Failed to put cluster settings. If the settings have never been set before, "
            "this may cause unexpected index creation when indexing documents into an "
            "index that does not exist, or may cause expected logs to not appear. If this "
            "is not the first time running Onyx against this instance of OpenSearch, these "
            "settings have likely already been set. Not taking any further action..."
        )
    min_max_normalization_pipeline_name, min_max_normalization_pipeline_config = (
        get_min_max_normalization_pipeline_name_and_config()
    )
    zscore_normalization_pipeline_name, zscore_normalization_pipeline_config = (
        get_zscore_normalization_pipeline_name_and_config()
    )
    client.create_search_pipeline(
        pipeline_id=min_max_normalization_pipeline_name,
        pipeline_body=min_max_normalization_pipeline_config,
    )
    client.create_search_pipeline(
        pipeline_id=zscore_normalization_pipeline_name,
        pipeline_body=zscore_normalization_pipeline_config,
    )


def convert_retrieved_opensearch_chunk_to_inference_chunk_uncleaned(
    chunk: DocumentChunkWithoutVectors,
    score: float | None,
    highlights: dict[str, list[str]],
) -> InferenceChunkUncleaned:
    """
    Generates an inference chunk from an OpenSearch document chunk, its score,
    and its match highlights.

    Args:
        chunk: The document chunk returned by OpenSearch.
        score: The document chunk match score as calculated by OpenSearch. Only
            relevant for searches like hybrid search. It is acceptable for this
            value to be None for results from other queries like ID-based
            retrieval as a match score makes no sense in those contexts.
        highlights: Maps schema property name to a list of highlighted snippets
            with match terms wrapped in tags (e.g. "something <hi>keyword</hi>
            other thing").

    Returns:
        An Onyx inference chunk representation.
    """
    return InferenceChunkUncleaned(
        chunk_id=chunk.chunk_index,
        blurb=chunk.blurb,
        # Includes extra content prepended/appended during indexing.
        content=chunk.content,
        # When we read a string and turn it into a dict the keys will be
        # strings, but in this case they need to be ints.
        source_links=(
            {int(k): v for k, v in json.loads(chunk.source_links).items()}
            if chunk.source_links
            else None
        ),
        image_file_id=chunk.image_file_id,
        # Deprecated. Fill in some reasonable default.
        section_continuation=False,
        document_id=chunk.document_id,
        source_type=DocumentSource(chunk.source_type),
        source_types=tuple(DocumentSource(source) for source in chunk.source_types),
        semantic_identifier=chunk.semantic_identifier,
        title=chunk.title,
        boost=chunk.global_boost,
        score=score,
        hidden=chunk.hidden,
        metadata=(
            convert_metadata_list_of_strings_to_dict(chunk.metadata_list)
            if chunk.metadata_list
            else {}
        ),
        # Extract highlighted snippets from the content field, if available. In
        # the future we may want to match on other fields too, currently we only
        # use the content field.
        match_highlights=highlights.get(CONTENT_FIELD_NAME, []),
        # TODO(andrei) Consider storing a chunk content index instead of a full
        # string when working on chunk content augmentation.
        doc_summary=chunk.doc_summary,
        # TODO(andrei) Same thing as above.
        chunk_context=chunk.chunk_context,
        updated_at=chunk.last_updated,
        primary_owners=chunk.primary_owners,
        secondary_owners=chunk.secondary_owners,
        # TODO(andrei) Same thing as chunk_context above.
        metadata_suffix=chunk.metadata_suffix,
    )


def _convert_onyx_chunk_to_opensearch_document(
    chunk: DocMetadataAwareIndexChunk,
) -> DocumentChunk:
    filtered_blurb = remove_invalid_unicode_chars(chunk.blurb)
    _title = chunk.source_document.get_title_for_document_index()
    filtered_title = remove_invalid_unicode_chars(_title) if _title else None
    filtered_content = remove_invalid_unicode_chars(
        generate_enriched_content_for_chunk_text(chunk)
    )
    filtered_semantic_identifier = remove_invalid_unicode_chars(
        chunk.source_document.semantic_identifier
    )
    filtered_metadata_suffix = remove_invalid_unicode_chars(
        chunk.metadata_suffix_keyword
    )
    _metadata_list = chunk.source_document.get_metadata_str_attributes()
    filtered_metadata_list = (
        [remove_invalid_unicode_chars(metadata) for metadata in _metadata_list]
        if _metadata_list
        else None
    )
    source_types = chunk.source_types or (chunk.source_document.source,)
    return DocumentChunk(
        document_id=chunk.source_document.id,
        chunk_index=chunk.chunk_id,
        # get_title_for_document_index falls back to semantic_identifier when
        # title is None (but not empty string).
        title=filtered_title,
        content=filtered_content,
        content_vector=chunk.embeddings.full_embedding,
        source_type=source_types[0].value,
        source_types=tuple(source.value for source in source_types),
        metadata_list=filtered_metadata_list,
        metadata_suffix=filtered_metadata_suffix,
        last_updated=chunk.source_document.doc_updated_at,
        created_at=chunk.source_document.doc_created_at,
        public=chunk.access.is_public,
        access_control_list=generate_opensearch_filtered_access_control_list(
            chunk.access
        ),
        cc_pair_ids=chunk.cc_pair_ids or None,
        global_boost=chunk.boost,
        semantic_identifier=filtered_semantic_identifier,
        image_file_id=chunk.image_file_id,
        # Small optimization, if this list is empty we can supply None to
        # OpenSearch and it will not store any data at all for this field, which
        # is different from supplying an empty list.
        source_links=json.dumps(chunk.source_links) if chunk.source_links else None,
        blurb=filtered_blurb,
        doc_summary=chunk.doc_summary,
        chunk_context=chunk.chunk_context,
        # Small optimization, if this list is empty we can supply None to
        # OpenSearch and it will not store any data at all for this field, which
        # is different from supplying an empty list.
        document_sets=list(chunk.document_sets) if chunk.document_sets else None,
        # Small optimization, if this list is empty we can supply None to
        # OpenSearch and it will not store any data at all for this field, which
        # is different from supplying an empty list.
        user_projects=chunk.user_project or None,
        personas=chunk.personas or None,
        primary_owners=get_experts_stores_representations(
            chunk.source_document.primary_owners
        ),
        secondary_owners=get_experts_stores_representations(
            chunk.source_document.secondary_owners
        ),
        # TODO(andrei): Consider not even getting this from
        # DocMetadataAwareIndexChunk and instead using OpenSearchDocumentIndex's
        # instance variable. One source of truth -> less chance of a very bad
        # bug in prod.
        tenant_id=TenantState(tenant_id=chunk.tenant_id, multitenant=MULTI_TENANT),
        # Store ancestor hierarchy node IDs for hierarchy-based filtering.
        ancestor_hierarchy_node_ids=chunk.ancestor_hierarchy_node_ids or None,
    )


def _with_stored_content(mappings: dict[str, Any]) -> dict[str, Any]:
    """A copy of the mappings with the content field stored separately, as
    indices created before it was dropped have it."""
    return {
        **mappings,
        "properties": {
            **mappings["properties"],
            CONTENT_FIELD_NAME: {
                **mappings["properties"][CONTENT_FIELD_NAME],
                "store": True,
            },
        },
    }


def _with_vector_encoder(
    mappings: dict[str, Any], encoder: dict[str, Any]
) -> dict[str, Any]:
    """A copy of the mappings with the content vector's encoder replaced."""
    content_vector: dict[str, Any] = mappings["properties"][CONTENT_VECTOR_FIELD_NAME]
    method: dict[str, Any] = content_vector["method"]
    return {
        **mappings,
        "properties": {
            **mappings["properties"],
            CONTENT_VECTOR_FIELD_NAME: {
                **content_vector,
                "method": {
                    **method,
                    "parameters": {**method["parameters"], "encoder": encoder},
                },
            },
        },
    }


class OpenSearchDocumentIndex(DocumentIndex):
    """OpenSearch-specific implementation of the DocumentIndex interface.

    This class provides document indexing, retrieval, and management operations
    for an OpenSearch search engine instance. It handles the complete lifecycle
    of document chunks within a specific OpenSearch index/schema.

    Each kind of embedding used should correspond to a different instance of
    this class, and therefore a different index in OpenSearch.

    If in a multitenant environment and
    VERIFY_CREATE_OPENSEARCH_INDEX_ON_INIT_MT, will verify and create the index
    if necessary on initialization. This is because there is no logic which runs
    on cluster restart which scans through all search settings over all tenants
    and creates the relevant indices.

    Args:
        tenant_state: The tenant state of the caller.
        index_name: The name of the index to interact with.
        embedding_dim: The dimensionality of the embeddings used for the index.
        vector_quantization: The scalar quantization of the index vector
            fields. Used when the index is created and when it is searched.
    """

    def __init__(
        self,
        tenant_state: TenantState,
        index_name: str,
        embedding_dim: int,
        vector_quantization: VectorQuantization,
    ) -> None:
        self._index_name: str = index_name
        self._tenant_state: TenantState = tenant_state
        self._vector_quantization: VectorQuantization = vector_quantization
        self._client = OpenSearchIndexClient(index_name=self._index_name)

        if (
            self._tenant_state.multitenant
            and VERIFY_CREATE_OPENSEARCH_INDEX_ON_INIT_MT
            and index_name not in _verified_index_names_for_current_process
        ):
            try:
                self.verify_and_create_index_if_necessary(embedding_dim=embedding_dim)
            except OpenSearchIndexWriteBlockedError as e:
                # Existing index, still readable — don't fail the caller. Not
                # cached as verified, so a later init retries the mapping
                # refresh once the block clears.
                logger.error(
                    "Index %s is write-blocked; continuing without the mapping "
                    "refresh. Search still works, but indexing will fail until "
                    "the block is cleared (usually by freeing disk space below "
                    "the flood-stage watermark). Error: %s",
                    index_name,
                    e,
                )
            else:
                _verified_index_names_for_current_process.add(index_name)

    def verify_and_create_index_if_necessary(self, embedding_dim: int) -> None:
        """Verifies and creates the index if necessary.

        Also puts the desired cluster settings if not in a multitenant
        environment.

        Also puts the desired search pipeline state if not in a multitenant
        environment, creating the pipelines if they do not exist and updating
        them otherwise.

        In a multitenant environment, the above steps happen explicitly on
        setup.

        Args:
            embedding_dim: Vector dimensionality for the vector similarity part
                of the search.

        Raises:
            Exception: There was an error verifying or creating the index or
                search pipelines.
        """
        logger.debug(
            "[OpenSearchDocumentIndex] Verifying and creating index %s if necessary, with embedding dimension %s.",
            self._index_name,
            embedding_dim,
        )

        with cache_shared_lock(
            lock_name=f"{OnyxRedisLocks.OPENSEARCH_VERIFY_INDEX_LOCK_PREFIX}:{self._index_name}",
            max_time_lock_held_s=VERIFY_INDEX_LOCK_TTL_S,
            wait_for_lock_s=VERIFY_INDEX_LOCK_BLOCKING_TIMEOUT_S,
            logger=logger,
        ):
            if not self._tenant_state.multitenant:
                set_cluster_state(self._client)

            expected_mappings = DocumentSchema.get_document_schema(
                embedding_dim,
                self._tenant_state.multitenant,
                vector_quantization=self._vector_quantization,
            )

            if not self._client.index_exists():
                index_settings = DocumentSchema.get_index_settings_based_on_environment(
                    vector_quantization=self._vector_quantization
                )
                self._client.create_index(
                    mappings=expected_mappings,
                    settings=index_settings,
                )
            else:
                legacy_encoder: dict[str, Any] | None = (
                    self._unset_7_bit_confidence_interval_encoder()
                )
                if legacy_encoder is not None:
                    # OpenSearch cannot change an existing field's encoder, so
                    # keep this index's encoder until a reindex. The rest of the
                    # vector mapping, such as its dimension, is still checked.
                    logger.warning(
                        "Index %s uses 7-bit quantization without an explicit "
                        "confidence_interval, which clips vector values and "
                        "lowers recall. Reindex to apply the current setting.",
                        self._index_name,
                    )
                    expected_mappings = _with_vector_encoder(
                        expected_mappings, legacy_encoder
                    )
                content_field: dict[str, Any] | None = self._client.get_field_mapping(
                    CONTENT_FIELD_NAME
                )
                if content_field is not None and content_field.get("store"):
                    # OpenSearch cannot change an existing field's store
                    # setting, so keep the stored copy until a reindex drops it.
                    expected_mappings = _with_stored_content(expected_mappings)
                # Ensure schema is up to date by applying the current mappings.
                try:
                    self._client.put_mapping(expected_mappings)
                except Exception as e:
                    if is_cluster_block_error(e):
                        # The index exists and is readable; only this metadata
                        # write was rejected. Raise the targeted type so
                        # callers that can serve degraded can catch exactly
                        # this case (never a missing index / blocked create).
                        raise OpenSearchIndexWriteBlockedError(
                            f"Index {self._index_name} is write-blocked; the mapping "
                            "refresh was rejected."
                        ) from e
                    logger.error(
                        "Failed to update mappings for index %s. This likely means a field type was changed which requires reindexing. Error: %s",
                        self._index_name,
                        e,
                    )
                    raise

    def _unset_7_bit_confidence_interval_encoder(self) -> dict[str, Any] | None:
        """The index's encoder if this 7-bit index was built before
        confidence_interval was set explicitly (its encoder carries only the bit
        count), otherwise None."""
        if self._vector_quantization is not VectorQuantization.SCALAR_7_BIT:
            return None
        encoder: dict[str, Any] | None = self._client.get_vector_field_encoder(
            CONTENT_VECTOR_FIELD_NAME
        )
        if encoder != {"name": "sq", "parameters": {"bits": 7}}:
            return None
        return encoder

    def index(
        self,
        chunks: Iterable[DocMetadataAwareIndexChunk],
        indexing_metadata: IndexingMetadata,
    ) -> list[DocumentInsertionRecord]:
        """Indexes an iterable of document chunks into the document index.

        Groups up to MAX_CHUNKS_PER_DOC_BATCH chunks. For each group, one
        delete_by_query removes the existing chunks of the group's documents
        that this call has not deleted yet. Then one bulk call writes the
        group's chunks. A typical batch thus costs two round trips, not two
        per document.

        NOTE: It is assumed that chunks for a given document are not spread out
        over multiple index() calls.

        Args:
            chunks: Document chunks with all of the information needed for
                indexing to the document index.
            indexing_metadata: Information about chunk counts for efficient
                cleaning / updating.

        Raises:
            Exception: Failed to index some or all of the chunks for the
                specified documents.

        Returns:
            List of document IDs which map to unique documents as well as if the
                document is newly indexed or had already existed and was just
                updated.
        """
        total_chunks = sum(
            cc.new_chunk_cnt
            for cc in indexing_metadata.doc_id_to_chunk_cnt_diff.values()
        )
        logger.debug(
            "[OpenSearchDocumentIndex] Indexing %s chunks from %s documents for index %s.",
            total_chunks,
            len(indexing_metadata.doc_id_to_chunk_cnt_diff),
            self._index_name,
        )

        document_indexing_results: list[DocumentInsertionRecord] = []
        deleted_doc_ids: set[str] = set()

        def _flush_chunks(group: list[DocMetadataAwareIndexChunk]) -> None:
            if not group:
                raise RuntimeError("Bug: group is empty.")

            # An error midway can leave a doc with its chunks deleted and not
            # all of its new chunks indexed.
            chunk_batch: list[DocumentChunk] = [
                _convert_onyx_chunk_to_opensearch_document(chunk) for chunk in group
            ]
            # Delete all old chunks first so that no chunks dangle when a doc
            # now has fewer chunks. This also clears legacy chunks.
            docs_to_delete: list[str] = list(
                dict.fromkeys(
                    chunk.source_document.id
                    for chunk in group
                    if chunk.source_document.id not in deleted_doc_ids
                )
            )
            if docs_to_delete:
                num_chunks_deleted = self._client.delete_by_query(
                    DocumentQuery.delete_from_document_ids_query(
                        document_ids=docs_to_delete,
                        tenant_state=self._tenant_state,
                    )
                )
                deleted_doc_ids.update(docs_to_delete)
                # One delete cannot report a count per doc. A single doc gets
                # the exact answer; with several, a doc existed if Postgres
                # had chunks for it.
                for doc_id in docs_to_delete:
                    if num_chunks_deleted == 0:
                        already_existed = False
                    elif len(docs_to_delete) == 1:
                        already_existed = True
                    else:
                        counts = indexing_metadata.doc_id_to_chunk_cnt_diff.get(doc_id)
                        already_existed = (
                            counts is not None and counts.old_chunk_cnt > 0
                        )
                    # If indexing raises, the caller's retry logic discards
                    # this result list, so early recording is safe.
                    document_indexing_results.append(
                        DocumentInsertionRecord(
                            document_id=doc_id,
                            already_existed=already_existed,
                        )
                    )
            # This raises if a chunk of the same ID exists, which we do not
            # expect because we deleted all chunks.
            try:
                self._client.bulk_index_documents(
                    documents=chunk_batch,
                    tenant_state=self._tenant_state,
                )
            except BulkIndexError as e:
                # Most likely the deletion has not propagated through the index
                # yet ("version_conflict_engine_exception ... document already
                # exists"). Refresh the index and try one more time. We do not
                # refresh after each of these deletes because this may become
                # expensive.
                logger.warning(
                    "Failed to bulk index documents: %s. Refreshing index and trying again.",
                    e,
                )
                self._client.refresh_index()
                self._client.bulk_index_documents(
                    documents=chunk_batch,
                    tenant_state=self._tenant_state,
                    # Some chunks of this group may exist now, so do not fail
                    # in that case.
                    update_if_exists=True,
                )

        current_group: list[DocMetadataAwareIndexChunk] = []
        for chunk in chunks:
            current_group.append(chunk)
            if len(current_group) >= MAX_CHUNKS_PER_DOC_BATCH:
                _flush_chunks(current_group)
                current_group = []

        if current_group:
            _flush_chunks(current_group)

        return document_indexing_results

    def delete(
        self,
        document_id: str,
        chunk_count: int | None = None,  # noqa: ARG002
    ) -> int:
        """Deletes all chunks for a given document.

        Does nothing if the specified document ID does not exist.

        TODO(andrei): Consider implementing this method to delete on document
        chunk IDs vs querying for matching document chunks. Unclear if this is
        any better though.

        Args:
            document_id: The unique identifier for the document as represented
                in Onyx, not necessarily in the document index.
            chunk_count: The number of chunks in OpenSearch for the document.
                Defaults to None.

        Raises:
            Exception: Failed to delete some or all of the chunks for the
                document.

        Returns:
            The number of chunks successfully deleted.
        """
        logger.debug(
            "[OpenSearchDocumentIndex] Deleting document %s from index %s.",
            document_id,
            self._index_name,
        )
        query_body = DocumentQuery.delete_from_document_id_query(
            document_id=document_id,
            tenant_state=self._tenant_state,
        )
        # delete_by_query only matches refreshed chunks. Refresh first so that
        # chunks written just before this delete do not survive it.
        self._client.refresh_index()
        return self._client.delete_by_query(query_body)

    def delete_documents(self, document_ids: list[str]) -> int:
        if not document_ids:
            return 0
        query_body = DocumentQuery.delete_from_document_ids_query(
            document_ids=document_ids,
            tenant_state=self._tenant_state,
        )
        # As in delete: chunks written just before must not survive.
        self._client.refresh_index()
        return self._client.delete_by_query(query_body)

    def get_documents_with_any_chunk(self, document_ids: list[str]) -> set[str]:
        """Gets the IDs of the documents that have at least one chunk in this index.

        Scans all chunks rather than probing chunk 0, so a document that lost only its
        first chunk still counts as present. Refreshes the index first, because the
        scan is a search and a search cannot see unrefreshed writes.
        """
        if not document_ids:
            return set()
        self._client.refresh_index()
        found: set[str] = set()
        for page in self._client.iter_chunks_for_doc_ids(
            document_ids, tenant_state=self._tenant_state
        ):
            found.update(chunk.document_id for chunk in page)
        return found

    def get_documents_missing_chunks(self, document_ids: list[str]) -> list[str]:
        """Gets the IDs of the documents whose chunk 0 is not in this index.

        The result keeps the input order. Only chunk 0 is checked: comparing full
        chunk counts against Postgres would flag a document re-indexed mid-port as
        missing, because its count changed after the port copied it.
        """
        unique_ids = list(dict.fromkeys(document_ids))
        if not unique_ids:
            return []
        chunk_id_to_doc_id = {
            get_opensearch_doc_chunk_id(
                tenant_state=self._tenant_state,
                document_id=document_id,
                chunk_index=0,
            ): document_id
            for document_id in unique_ids
        }
        found = self._client.get_existing_chunk_ids(list(chunk_id_to_doc_id.keys()))
        return [
            doc_id
            for chunk_id, doc_id in chunk_id_to_doc_id.items()
            if chunk_id not in found
        ]

    def delete_port_written_chunks(self, document_ids: list[str]) -> int:
        """Delete only port-written chunks (written_by_port=true) for the given docs.

        Used by the orphan sweep to remove a doc a create-only port copy resurrected,
        without touching a legitimately re-added doc (whose forward-written chunks are
        unmarked). Dedups and batches the ids under the OpenSearch terms cap so a large
        mid-port purge can't build an oversized terms query. Returns chunks deleted.
        """
        unique_ids = list(dict.fromkeys(document_ids))
        if not unique_ids:
            return 0
        deleted = 0
        for i in range(0, len(unique_ids), _PORT_ORPHAN_DELETE_BATCH_SIZE):
            batch = unique_ids[i : i + _PORT_ORPHAN_DELETE_BATCH_SIZE]
            query_body = DocumentQuery.delete_port_written_chunks_query(
                document_ids=batch,
                tenant_state=self._tenant_state,
            )
            deleted += self._client.delete_by_query(query_body)
        return deleted

    def set_cc_pair_ids(self, doc_id_to_cc_pair_ids: dict[str, list[int]]) -> int:
        """Sets cc_pair_ids on every chunk of the given documents, without
        needing chunk counts. Documents with no chunks are skipped. Returns the
        number of chunks updated."""
        if not doc_id_to_cc_pair_ids:
            return 0
        query_body = DocumentQuery.set_cc_pair_ids_query(
            doc_id_to_cc_pair_ids=doc_id_to_cc_pair_ids,
            tenant_state=self._tenant_state,
        )
        return self._client.update_by_query(query_body)

    def update(
        self,
        update_requests: list[MetadataUpdateRequest],
        surface_document_missing: bool = False,
    ) -> None:
        """Updates some set of chunks.

        NOTE: Will raise if one of the specified document chunks do not exist.
        This may be due to a concurrent ongoing indexing operation. In that
        event callers are expected to retry after a bit once the state of the
        document index is updated.
        NOTE: Documents whose chunk count is unknown (not yet indexed) or 0
        (e.g. concurrently deleted) are skipped with a warning rather than
        raising. The indexing pipeline will write the latest metadata shortly.
        NOTE: Will no-op if an update request has no fields to update.

        TODO(andrei): Consider exploring a batch API for OpenSearch for this
        operation.

        Args:
            update_requests: A list of update requests, each containing a list
                of document IDs and the fields to update. The field updates
                apply to all of the specified documents in each update request.

        Raises:
            Exception: Failed to update some or all of the chunks for the
                specified documents.
        """
        logger.debug(
            "[OpenSearchDocumentIndex] Processing %s chunk requests for index %s.",
            len(update_requests),
            self._index_name,
        )
        # When surfacing, keep going past a missing-doc request so later
        # requests still update; attribute only the docs that were truly missing.
        missing_chunk_ids: list[str] = []
        missing_document_ids: set[str] = set()
        for update_request in update_requests:
            properties_to_update: dict[str, Any] = {}
            # TODO(andrei): Nit but consider if we can use DocumentChunk here so
            # we don't have to think about passing in the appropriate types into
            # this dict.
            if update_request.access is not None:
                properties_to_update[PUBLIC_FIELD_NAME] = (
                    update_request.access.is_public
                )
                properties_to_update[ACCESS_CONTROL_LIST_FIELD_NAME] = (
                    generate_opensearch_filtered_access_control_list(
                        update_request.access
                    )
                )
            if update_request.cc_pair_ids is not None:
                properties_to_update[CC_PAIR_IDS_FIELD_NAME] = sorted(
                    update_request.cc_pair_ids
                )
            if update_request.document_sets is not None:
                properties_to_update[DOCUMENT_SETS_FIELD_NAME] = list(
                    update_request.document_sets
                )
            if update_request.boost is not None:
                properties_to_update[GLOBAL_BOOST_FIELD_NAME] = int(
                    update_request.boost
                )
            if update_request.hidden is not None:
                properties_to_update[HIDDEN_FIELD_NAME] = update_request.hidden
            if update_request.project_ids is not None:
                properties_to_update[USER_PROJECTS_FIELD_NAME] = list(
                    update_request.project_ids
                )
            if update_request.persona_ids is not None:
                properties_to_update[PERSONAS_FIELD_NAME] = list(
                    update_request.persona_ids
                )
            if update_request.source_types:
                source_values = [
                    source.value
                    for source in sorted(
                        set(update_request.source_types),
                        key=lambda source: source.value,
                    )
                ]
                properties_to_update[SOURCE_TYPE_FIELD_NAME] = (
                    source_values[0] if len(source_values) == 1 else source_values
                )
            if update_request.created_at is not None:
                # Stored as epoch seconds
                properties_to_update[CREATED_AT_FIELD_NAME] = int(
                    datetime_to_utc(update_request.created_at).timestamp()
                )

            if not properties_to_update:
                if len(update_request.document_ids) > 1:
                    update_string = f"{len(update_request.document_ids)} documents"
                else:
                    update_string = f"document {update_request.document_ids[0]}"
                logger.warning(
                    "[OpenSearchDocumentIndex] Tried to update %s with no specified update fields. This will be a no-op.",
                    update_string,
                )
                continue

            doc_chunk_ids_to_update: list[str] = []
            chunk_id_to_doc_id: dict[str, str] = {}
            for doc_id in update_request.document_ids:
                doc_chunk_count = update_request.doc_id_to_chunk_cnt.get(doc_id, -1)
                if doc_chunk_count < 0:
                    # The chunk count is not known. This is a benign race between
                    # doc indexing and this update step, which run concurrently
                    # when a doc is indexed. The indexing step will set the chunk
                    # count (and write the latest metadata/permissions) shortly,
                    # so skip this doc rather than failing the whole update.
                    # TODO(andrei): Fix the aforementioned race condition.
                    logger.warning(
                        "[OpenSearchDocumentIndex] Skipping update for document %s: "
                        "its chunk count is not yet known. The document was likely just "
                        "added to the indexing pipeline and the chunk count will be "
                        "updated shortly.",
                        doc_id,
                    )
                    continue
                if doc_chunk_count == 0:
                    # A chunk count of 0 typically reflects a concurrent delete +
                    # metadata sync. There are no chunks to update, so skip this
                    # doc rather than failing the whole update.
                    logger.warning(
                        "[OpenSearchDocumentIndex] Skipping update for document %s: "
                        "its chunk count is 0.",
                        doc_id,
                    )
                    continue

                for chunk_index in range(doc_chunk_count):
                    document_chunk_id = get_opensearch_doc_chunk_id(
                        tenant_state=self._tenant_state,
                        document_id=doc_id,
                        chunk_index=chunk_index,
                    )
                    doc_chunk_ids_to_update.append(document_chunk_id)
                    chunk_id_to_doc_id[document_chunk_id] = doc_id

            try:
                self._client.bulk_update_documents(
                    document_chunk_ids=doc_chunk_ids_to_update,
                    properties_to_update=properties_to_update,
                    # Normal metadata sync tolerates benign 404s (indexing race);
                    # a port surfaces them instead so deferred-sync can retry.
                    ignore_missing=not surface_document_missing,
                    surface_document_missing=surface_document_missing,
                )
            except OpenSearchDocumentMissingError as e:
                # Only raised when surfacing; record the missing docs and keep
                # processing the remaining requests.
                missing_chunk_ids.extend(e.missing_chunk_ids)
                missing_document_ids.update(
                    chunk_id_to_doc_id[cid]
                    for cid in e.missing_chunk_ids
                    if cid in chunk_id_to_doc_id
                )

        if missing_chunk_ids:
            raise OpenSearchDocumentMissingError(
                missing_chunk_ids, sorted(missing_document_ids)
            )

    def id_based_retrieval(
        self,
        chunk_requests: list[DocumentSectionRequest],
        filters: IndexFilters,
        # TODO(andrei): Remove this from the interface at some point; we
        # should not be exposing this.
        batch_retrieval: bool = False,  # noqa: ARG002
        # TODO(andrei): Add a param for whether to retrieve hidden docs.
    ) -> list[InferenceChunk]:
        """
        TODO(andrei): Consider implementing this method to retrieve on document
        chunk IDs vs querying for matching document chunks.
        """
        logger.debug(
            "[OpenSearchDocumentIndex] Retrieving %s chunks for index %s.",
            len(chunk_requests),
            self._index_name,
        )
        self._log_cc_pair_access_shadow_disagreement(
            filters,
            document_ids=sorted(
                {chunk_request.document_id for chunk_request in chunk_requests}
            ),
        )
        results: list[InferenceChunk] = []
        for chunk_request in chunk_requests:
            search_hits: list[SearchHit[DocumentChunkWithoutVectors]] = []
            query_body = DocumentQuery.get_from_document_id_query(
                document_id=chunk_request.document_id,
                tenant_state=self._tenant_state,
                # NOTE: Index filters includes metadata tags which were filtered
                # for invalid unicode at indexing time. In theory it would be
                # ideal to do filtering here as well, in practice we never did
                # that in the former Vespa codepath and have not seen issues in
                # production, so we deliberately conform to the existing logic
                # in order to not unknowningly introduce a possible bug.
                index_filters=filters,
                include_hidden=False,
                max_chunk_size=chunk_request.max_chunk_size,
                min_chunk_index=chunk_request.min_chunk_ind,
                max_chunk_index=chunk_request.max_chunk_ind,
            )
            search_hits = self._client.search(
                body=query_body,
                search_pipeline_id=None,
                search_type=OpenSearchSearchType.DOC_ID_RETRIEVAL,
            )
            inference_chunks_uncleaned: list[InferenceChunkUncleaned] = [
                convert_retrieved_opensearch_chunk_to_inference_chunk_uncleaned(
                    search_hit.document_chunk, None, {}
                )
                for search_hit in search_hits
            ]
            inference_chunks: list[InferenceChunk] = cleanup_content_for_chunks(
                inference_chunks_uncleaned
            )
            results.extend(inference_chunks)
        return results

    def leading_chunks_retrieval(
        self,
        filters: IndexFilters,
        max_chunk_index: int,
    ) -> list[InferenceChunk]:
        # Without it, the query would read the start of every document.
        if not filters.attached_document_ids:
            raise ValueError("Set attached_document_ids to choose the documents.")
        # The other knowledge filters are joined to it with OR and would add
        # documents outside the list.
        if (
            filters.hierarchy_node_ids
            or filters.document_set
            or filters.persona_id_filter is not None
            or filters.project_id_filter is not None
        ):
            raise ValueError("Only attached_document_ids may choose the documents.")
        # One query returns at most this many chunks.
        if (
            len(filters.attached_document_ids) * (max_chunk_index + 1)
            > DEFAULT_OPENSEARCH_MAX_RESULT_WINDOW
        ):
            raise ValueError("Too many chunks requested for one query.")
        self._log_cc_pair_access_shadow_disagreement(filters)
        query_body = DocumentQuery.get_from_document_id_query(
            document_id=None,
            tenant_state=self._tenant_state,
            index_filters=filters,
            include_hidden=False,
            max_chunk_size=DEFAULT_MAX_CHUNK_SIZE,
            min_chunk_index=0,
            max_chunk_index=max_chunk_index,
        )
        search_hits: list[SearchHit[DocumentChunkWithoutVectors]] = self._client.search(
            body=query_body,
            search_pipeline_id=None,
            search_type=OpenSearchSearchType.DOC_ID_RETRIEVAL,
        )
        return cleanup_content_for_chunks(
            [
                convert_retrieved_opensearch_chunk_to_inference_chunk_uncleaned(
                    search_hit.document_chunk, None, {}
                )
                for search_hit in search_hits
            ]
        )

    def _log_cc_pair_access_shadow_disagreement(
        self, filters: IndexFilters, document_ids: list[str] | None = None
    ) -> None:
        """In shadow mode, logs sample chunks where the old ACL filter and the
        cc-pair access filter disagree, within this retrieval's other filters
        and, if given, its document IDs. It runs two filter-only ID queries in
        the background, so the retrieval never waits for it. Results never
        depend on it, so errors are logged and not raised."""
        cc_pair_access = filters.cc_pair_access
        if (
            cc_pair_access is None
            or cc_pair_access.mode != CCPairAccessMode.SHADOW
            or filters.access_control_list is None
        ):
            return

        def _check() -> None:
            try:
                for visible_to_old_filter_only in (True, False):
                    chunk_ids = self._client.search_for_document_ids(
                        body=DocumentQuery.get_cc_pair_access_shadow_query(
                            tenant_state=self._tenant_state,
                            index_filters=filters,
                            cc_pair_access=cc_pair_access,
                            visible_to_old_filter_only=visible_to_old_filter_only,
                            num_hits=CC_PAIR_ACCESS_SHADOW_SAMPLE_SIZE,
                            timeout_s=CC_PAIR_ACCESS_SHADOW_QUERY_TIMEOUT_S,
                            document_ids=document_ids,
                        ),
                        search_type=OpenSearchSearchType.CC_PAIR_ACCESS_SHADOW,
                    )
                    if chunk_ids:
                        logger.warning(
                            "cc-pair access shadow: tenant=%s chunks visible only "
                            "to the %s filter (sample of up to %d): %s",
                            self._tenant_state.tenant_id,
                            "old" if visible_to_old_filter_only else "cc-pair",
                            CC_PAIR_ACCESS_SHADOW_SAMPLE_SIZE,
                            chunk_ids,
                        )
            except Exception:
                logger.exception("cc-pair access shadow comparison failed")

        try:
            _submit_cc_pair_access_shadow_check(_check)
        except Exception:
            logger.exception("cc-pair access shadow comparison could not start")

    def hybrid_retrieval(
        self,
        query: str,
        query_embedding: Embedding,
        # TODO(andrei): This param is not great design, get rid of it.
        final_keywords: list[str] | None,
        query_type: QueryType,  # noqa: ARG002
        filters: IndexFilters,
        num_to_retrieve: int,
    ) -> list[InferenceChunk]:
        # TODO(andrei): There is some duplicated logic in this function with
        # others in this file.
        logger.debug(
            "[OpenSearchDocumentIndex] Hybrid retrieving %s chunks for index %s.",
            num_to_retrieve,
            self._index_name,
        )
        self._log_cc_pair_access_shadow_disagreement(filters)
        # TODO(andrei): This could be better, the caller should just make this
        # decision when passing in the query param. See the above comment in the
        # function signature.
        final_query = " ".join(final_keywords) if final_keywords else query
        # Only a single-shard search fetches every hybrid candidate; a
        # multi-shard search already fetches only the top hits, and a second
        # request would go to every shard. Explain describes the hybrid
        # scoring, so it keeps one request.
        chunk_keys_only = (
            not OPENSEARCH_EXPLAIN_ENABLED and self._is_single_shard_index()
        )
        query_body = DocumentQuery.get_hybrid_search_query(
            query_text=final_query,
            query_vector=query_embedding,
            num_hits=num_to_retrieve,
            tenant_state=self._tenant_state,
            # NOTE: Index filters includes metadata tags which were filtered
            # for invalid unicode at indexing time. In theory it would be
            # ideal to do filtering here as well, in practice we never did
            # that in the former Vespa codepath and have not seen issues in
            # production, so we deliberately conform to the existing logic
            # in order to not unknowningly introduce a possible bug.
            index_filters=filters,
            include_hidden=False,
            vector_quantization=self._vector_quantization,
            chunk_keys_only=chunk_keys_only,
        )
        normalization_pipeline_name, _ = get_normalization_pipeline_name_and_config()
        search_hits: list[SearchHit[DocumentChunkWithoutVectors]]
        if chunk_keys_only:
            search_hits = self._get_hybrid_search_hits_by_chunk_keys(
                query_body=query_body,
                query_text=final_query,
                normalization_pipeline_name=normalization_pipeline_name,
                filters=filters,
                include_hidden=False,
            )
        else:
            search_hits = self._client.search(
                body=query_body,
                search_pipeline_id=normalization_pipeline_name,
                search_type=OpenSearchSearchType.HYBRID,
            )

        # Good place for a breakpoint to inspect the search hits if you have
        # "explain" enabled.
        inference_chunks_uncleaned: list[InferenceChunkUncleaned] = [
            convert_retrieved_opensearch_chunk_to_inference_chunk_uncleaned(
                search_hit.document_chunk, search_hit.score, search_hit.match_highlights
            )
            for search_hit in search_hits
        ]
        inference_chunks: list[InferenceChunk] = cleanup_content_for_chunks(
            inference_chunks_uncleaned
        )

        return inference_chunks

    def _is_single_shard_index(self) -> bool:
        """Returns whether the index has one primary shard.

        If the shard count cannot be read, returns False so hybrid search uses
        the single-request path.
        """
        try:
            return self._client.get_number_of_shards() == 1
        except Exception:
            logger.warning(
                "Could not read the shard count of index %s; using the single-request hybrid search.",
                self._index_name,
                exc_info=True,
            )
            return False

    def _get_hybrid_search_hits_by_chunk_keys(
        self,
        query_body: dict[str, Any],
        query_text: str,
        normalization_pipeline_name: str,
        filters: IndexFilters,
        include_hidden: bool,
    ) -> list[SearchHit[DocumentChunkWithoutVectors]]:
        """Runs a keys-only hybrid search, then fetches the top hits' source.

        A single-shard search fetches every hybrid candidate before
        normalization keeps the top hits, so reading only doc values there and
        the source of the top hits here avoids reading the source of
        candidates that are discarded. The source fetch applies the hybrid
        search filters again, so a chunk whose access changed between the two
        requests is dropped, and it returns the match highlights.
        """
        # Both requests read the same shard copies, so a replica that has not
        # refreshed yet cannot drop a hit the hybrid search returned.
        preference = uuid.uuid4().hex
        chunk_key_hits = self._client.search_for_chunk_keys(
            body=query_body,
            search_pipeline_id=normalization_pipeline_name,
            search_type=OpenSearchSearchType.HYBRID,
            preference=preference,
        )
        fetched_hits: list[SearchHit[DocumentChunkWithoutVectors]] = []
        for start in range(0, len(chunk_key_hits), _MAX_CHUNK_KEYS_PER_FETCH):
            fetch_body = DocumentQuery.get_from_chunk_keys_query(
                chunk_keys=[
                    (hit.document_id, hit.chunk_index, hit.max_chunk_size)
                    for hit in chunk_key_hits[start : start + _MAX_CHUNK_KEYS_PER_FETCH]
                ],
                query_text=query_text,
                tenant_state=self._tenant_state,
                index_filters=filters,
                include_hidden=include_hidden,
            )
            fetched_hits.extend(
                self._client.search(
                    body=fetch_body,
                    search_pipeline_id=None,
                    search_type=OpenSearchSearchType.HYBRID_FETCH,
                    preference=preference,
                )
            )
        fetched_hits_by_key: dict[
            tuple[str, int, int], SearchHit[DocumentChunkWithoutVectors]
        ] = {
            (
                hit.document_chunk.document_id,
                hit.document_chunk.chunk_index,
                hit.document_chunk.max_chunk_size,
            ): hit
            for hit in fetched_hits
        }

        # Keep the hybrid order and scores. A chunk deleted, or no longer
        # matching the filters, between the two requests is dropped.
        search_hits: list[SearchHit[DocumentChunkWithoutVectors]] = []
        for hit in chunk_key_hits:
            fetched_hit = fetched_hits_by_key.get(
                (hit.document_id, hit.chunk_index, hit.max_chunk_size)
            )
            if fetched_hit is not None:
                search_hits.append(
                    SearchHit[DocumentChunkWithoutVectors](
                        document_chunk=fetched_hit.document_chunk,
                        score=hit.score,
                        match_highlights=fetched_hit.match_highlights,
                    )
                )
        return search_hits

    def keyword_retrieval(
        self,
        query: str,
        filters: IndexFilters,
        num_to_retrieve: int,
        include_hidden: bool = False,
    ) -> list[InferenceChunk]:
        # TODO(andrei): There is some duplicated logic in this function with
        # others in this file.
        logger.debug(
            "[OpenSearchDocumentIndex] Keyword retrieving %s chunks for index %s.",
            num_to_retrieve,
            self._index_name,
        )
        self._log_cc_pair_access_shadow_disagreement(filters)
        query_body = DocumentQuery.get_keyword_search_query(
            query_text=query,
            num_hits=num_to_retrieve,
            tenant_state=self._tenant_state,
            # NOTE: Index filters includes metadata tags which were filtered
            # for invalid unicode at indexing time. In theory it would be
            # ideal to do filtering here as well, in practice we never did
            # that in the former Vespa codepath and have not seen issues in
            # production, so we deliberately conform to the existing logic
            # in order to not unknowningly introduce a possible bug.
            index_filters=filters,
            include_hidden=include_hidden,
        )
        search_hits: list[SearchHit[DocumentChunkWithoutVectors]] = self._client.search(
            body=query_body,
            search_pipeline_id=None,
            search_type=OpenSearchSearchType.KEYWORD,
        )

        inference_chunks_uncleaned: list[InferenceChunkUncleaned] = [
            convert_retrieved_opensearch_chunk_to_inference_chunk_uncleaned(
                search_hit.document_chunk, search_hit.score, search_hit.match_highlights
            )
            for search_hit in search_hits
        ]
        inference_chunks: list[InferenceChunk] = cleanup_content_for_chunks(
            inference_chunks_uncleaned
        )

        return inference_chunks

    def count_keyword_terms(self, query: str) -> KeywordTermCounts:
        # The keyword text hybrid_retrieval matches. Title and content share
        # one analyzer, so one field covers both.
        terms = self._client.analyze(
            " ".join(strip_stopwords(query)) or query, field=CONTENT_FIELD_NAME
        )
        return KeywordTermCounts(total=len(terms), distinct=len(set(terms)))

    def match_documents_by_content(
        self,
        request: ContentMatchRequest,
        date_field: ContentMatchDateField,
        descending: bool,
        after: ContentMatchKey | None,
        limit: int,
    ) -> list[ContentMatchKey]:
        body = DocumentQuery.get_content_match_query(
            request=request,
            tenant_state=self._tenant_state,
            date_field=date_field,
            descending=descending,
            after=after,
            limit=limit,
        )
        return self._client.search_for_document_date_keys(
            body=body,
            date_field_name=CONTENT_MATCH_DATE_FIELD_NAMES[date_field],
            search_type=OpenSearchSearchType.CONTENT_MATCH,
        )

    def count_phrase_terms(self, phrase: str) -> int:
        # A content match analyzes the phrase as it is, with no stopword list
        # of its own. Title and content share one analyzer.
        return len(self._client.analyze(phrase, field=CONTENT_FIELD_NAME))

    def count_documents_by_content(
        self,
        request: ContentMatchRequest,
        max_count: int,
        deadline: float | None = None,
    ) -> ContentMatchCount:
        count = 0
        after_document_id: str | None = None
        while True:
            try:
                page = self._client.search_for_document_id_page(
                    body=DocumentQuery.get_content_count_query(
                        request=request,
                        tenant_state=self._tenant_state,
                        after_document_id=after_document_id,
                        page_size=_CONTENT_COUNT_PAGE_SIZE,
                    ),
                    search_type=OpenSearchSearchType.CONTENT_COUNT,
                )
            except SEARCH_TIMEOUT_ERRORS:
                # Keep the pages already counted; with none, the call fails.
                if after_document_id is None:
                    raise
                return ContentMatchCount(count=count, is_complete=False)
            count += len(page.document_ids)
            if len(page.document_ids) < _CONTENT_COUNT_PAGE_SIZE:
                return ContentMatchCount(count=count, is_complete=True)
            if count >= max_count or (
                deadline is not None and time.monotonic() >= deadline
            ):
                return ContentMatchCount(count=count, is_complete=False)
            after_document_id = page.after_document_id

    def semantic_retrieval(
        self,
        query_embedding: Embedding,
        filters: IndexFilters,
        num_to_retrieve: int,
    ) -> list[InferenceChunk]:
        # TODO(andrei): There is some duplicated logic in this function with
        # others in this file.
        logger.debug(
            "[OpenSearchDocumentIndex] Semantic retrieving %s chunks for index %s.",
            num_to_retrieve,
            self._index_name,
        )
        self._log_cc_pair_access_shadow_disagreement(filters)
        query_body = DocumentQuery.get_semantic_search_query(
            query_embedding=query_embedding,
            num_hits=num_to_retrieve,
            tenant_state=self._tenant_state,
            # NOTE: Index filters includes metadata tags which were filtered
            # for invalid unicode at indexing time. In theory it would be
            # ideal to do filtering here as well, in practice we never did
            # that in the former Vespa codepath and have not seen issues in
            # production, so we deliberately conform to the existing logic
            # in order to not unknowningly introduce a possible bug.
            index_filters=filters,
            include_hidden=False,
            vector_quantization=self._vector_quantization,
        )
        search_hits: list[SearchHit[DocumentChunkWithoutVectors]] = self._client.search(
            body=query_body,
            search_pipeline_id=None,
            search_type=OpenSearchSearchType.SEMANTIC,
        )

        inference_chunks_uncleaned: list[InferenceChunkUncleaned] = [
            convert_retrieved_opensearch_chunk_to_inference_chunk_uncleaned(
                search_hit.document_chunk, search_hit.score, search_hit.match_highlights
            )
            for search_hit in search_hits
        ]
        inference_chunks: list[InferenceChunk] = cleanup_content_for_chunks(
            inference_chunks_uncleaned
        )

        return inference_chunks

    def random_retrieval(
        self,
        filters: IndexFilters,
        num_to_retrieve: int = 10,
        dirty: bool | None = None,  # noqa: ARG002
    ) -> list[InferenceChunk]:
        logger.debug(
            "[OpenSearchDocumentIndex] Randomly retrieving %s chunks for index %s.",
            num_to_retrieve,
            self._index_name,
        )
        self._log_cc_pair_access_shadow_disagreement(filters)
        query_body = DocumentQuery.get_random_search_query(
            tenant_state=self._tenant_state,
            index_filters=filters,
            num_to_retrieve=num_to_retrieve,
        )
        search_hits: list[SearchHit[DocumentChunkWithoutVectors]] = self._client.search(
            body=query_body,
            search_pipeline_id=None,
            search_type=OpenSearchSearchType.RANDOM,
        )
        inference_chunks_uncleaned: list[InferenceChunkUncleaned] = [
            convert_retrieved_opensearch_chunk_to_inference_chunk_uncleaned(
                search_hit.document_chunk, search_hit.score, search_hit.match_highlights
            )
            for search_hit in search_hits
        ]
        inference_chunks: list[InferenceChunk] = cleanup_content_for_chunks(
            inference_chunks_uncleaned
        )

        return inference_chunks

    def index_raw_chunks(
        self, chunks: list[DocumentChunk], use_create_only: bool = False
    ) -> None:
        """Indexes raw document chunks into OpenSearch.

        Used by the reindex port. The reindex port
        passes use_create_only=True so its stale backlog snapshot can never
        overwrite a chunk a live/forward writer already owns in FUTURE (an
        existing chunk is a benign 409). The port is pure gap-fill backfill of
        PRESENT, which is always >= the port in recency, so it never needs to
        overwrite an existing chunk.
        """
        logger.debug(
            "[OpenSearchDocumentIndex] Indexing %s raw chunks for index %s.",
            len(chunks),
            self._index_name,
        )
        # Migration path (use_create_only=False): update_if_exists overwrites,
        # since the doc may already have been indexed during the OpenSearch
        # transition period. Port path (use_create_only=True): create-only, so
        # it never overwrites.
        self._client.bulk_index_documents(
            documents=chunks,
            tenant_state=self._tenant_state,
            update_if_exists=True,
            use_create_only=use_create_only,
        )


class OpenSearchIndexPair(DocumentIndex):
    """Pair wrapper that fans operations out to a primary OpenSearch index and
    an optional secondary one.

    Mirrors the previous ``OpenSearchOldDocumentIndex`` semantics minus the
    OLD-interface translation:
      - `index` writes only to primary (a separate pipeline backfills
        secondary).
      - `delete`, `update`, `verify_and_create_index_if_necessary` fan out to
        both.
      - All retrieval goes to primary.
    """

    def __init__(
        self,
        primary: OpenSearchDocumentIndex,
        secondary: OpenSearchDocumentIndex | None,
        # Embedding info needed at verify-and-create time per index.
        # TODO(andrei): This is dumb, fix this.
        secondary_embedding_dim: int | None = None,
        # INSTANT reindex-port: primary is a promoted, still-backfilling index; see update().
        primary_backfill_in_progress: bool = False,
    ) -> None:
        # Both secondary fields must be set together or both None — checked
        # here so a partially-set state surfaces early rather than deferring to
        # a less informative assertion in verify_and_create.
        secondary_set = secondary is not None
        dim_set = secondary_embedding_dim is not None
        if secondary_set != dim_set:
            raise ValueError(
                "Bug: Secondary OpenSearchDocumentIndex and secondary_embedding_dim "
                "must be set together or both be None. Got: "
                f"secondary={secondary_set}, embedding_dim={dim_set}."
            )
        self._primary = primary
        self._secondary = secondary
        self._secondary_embedding_dim = secondary_embedding_dim
        self._primary_backfill_in_progress = primary_backfill_in_progress

    def verify_and_create_index_if_necessary(self, embedding_dim: int) -> None:
        self._primary.verify_and_create_index_if_necessary(embedding_dim)
        if self._secondary is not None:
            if self._secondary_embedding_dim is None:
                raise RuntimeError("Bug: Secondary embedding dimension is not set.")
            self._secondary.verify_and_create_index_if_necessary(
                self._secondary_embedding_dim
            )

    def index(
        self,
        chunks: Iterable[DocMetadataAwareIndexChunk],
        indexing_metadata: IndexingMetadata,
    ) -> list[DocumentInsertionRecord]:
        return self._primary.index(chunks, indexing_metadata)

    def delete(self, document_id: str, chunk_count: int | None = None) -> int:
        total = self._primary.delete(document_id, chunk_count)
        if self._secondary is not None:
            total += self._secondary.delete(document_id, chunk_count)
        return total

    def delete_documents(self, document_ids: list[str]) -> int:
        total = self._primary.delete_documents(document_ids)
        if self._secondary is not None:
            total += self._secondary.delete_documents(document_ids)
        return total

    def update(self, update_requests: list[MetadataUpdateRequest]) -> None:
        if self._primary_backfill_in_progress:
            # A doc the port hasn't copied into this now-live primary yet is silently
            # missing; surface it (typed signal, like secondary) so the caller defers
            # instead of clearing needs_sync and letting the create-only port reinstall
            # a stale, possibly-revoked ACL nothing would correct.
            try:
                self._primary.update(update_requests, surface_document_missing=True)
            except OpenSearchDocumentMissingError as e:
                raise SecondaryIndexDocumentMissingError(e.missing_document_ids)
        else:
            self._primary.update(update_requests)
        if self._secondary is not None:
            # FUTURE may not have the doc yet (port); re-raise as a typed signal
            # carrying only the docs that were actually missing.
            try:
                self._secondary.update(update_requests, surface_document_missing=True)
            except OpenSearchDocumentMissingError as e:
                raise SecondaryIndexDocumentMissingError(e.missing_document_ids)

    def id_based_retrieval(
        self,
        chunk_requests: list[DocumentSectionRequest],
        filters: IndexFilters,
        batch_retrieval: bool = False,
    ) -> list[InferenceChunk]:
        return self._primary.id_based_retrieval(
            chunk_requests, filters, batch_retrieval
        )

    def leading_chunks_retrieval(
        self,
        filters: IndexFilters,
        max_chunk_index: int,
    ) -> list[InferenceChunk]:
        return self._primary.leading_chunks_retrieval(filters, max_chunk_index)

    def hybrid_retrieval(
        self,
        query: str,
        query_embedding: Embedding,
        final_keywords: list[str] | None,
        query_type: QueryType,
        filters: IndexFilters,
        num_to_retrieve: int,
    ) -> list[InferenceChunk]:
        return self._primary.hybrid_retrieval(
            query,
            query_embedding,
            final_keywords,
            query_type,
            filters,
            num_to_retrieve,
        )

    def keyword_retrieval(
        self,
        query: str,
        filters: IndexFilters,
        num_to_retrieve: int,
        include_hidden: bool = False,
    ) -> list[InferenceChunk]:
        return self._primary.keyword_retrieval(
            query, filters, num_to_retrieve, include_hidden=include_hidden
        )

    def count_keyword_terms(self, query: str) -> KeywordTermCounts:
        return self._primary.count_keyword_terms(query)

    def match_documents_by_content(
        self,
        request: ContentMatchRequest,
        date_field: ContentMatchDateField,
        descending: bool,
        after: ContentMatchKey | None,
        limit: int,
    ) -> list[ContentMatchKey]:
        return self._primary.match_documents_by_content(
            request, date_field, descending, after, limit
        )

    def count_documents_by_content(
        self,
        request: ContentMatchRequest,
        max_count: int,
        deadline: float | None = None,
    ) -> ContentMatchCount:
        return self._primary.count_documents_by_content(request, max_count, deadline)

    def count_phrase_terms(self, phrase: str) -> int:
        return self._primary.count_phrase_terms(phrase)

    def semantic_retrieval(
        self,
        query_embedding: Embedding,
        filters: IndexFilters,
        num_to_retrieve: int,
    ) -> list[InferenceChunk]:
        return self._primary.semantic_retrieval(
            query_embedding, filters, num_to_retrieve
        )

    def random_retrieval(
        self,
        filters: IndexFilters,
        num_to_retrieve: int = 10,
        dirty: bool | None = None,
    ) -> list[InferenceChunk]:
        return self._primary.random_retrieval(filters, num_to_retrieve, dirty)

    @property
    def primary(self) -> OpenSearchDocumentIndex:
        return self._primary

    @property
    def secondary(self) -> OpenSearchDocumentIndex | None:
        return self._secondary
