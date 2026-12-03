import contextlib
import time
from collections.abc import Generator
from uuid import uuid4

from sqlalchemy.orm import Session

from onyx.access.access import get_access_for_documents
from onyx.access.models import DocumentAccess
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CACHE_TRANSIENT_ERRORS, CacheLockLostError
from onyx.configs.constants import DEFAULT_BOOST, DocumentSource
from onyx.connectors.models import Document, IndexAttemptMetadata
from onyx.db.chunk import update_chunk_boost_components__no_commit
from onyx.db.document import (
    fetch_chunk_counts_for_documents,
    filter_existing_document_ids,
    get_cc_pair_ids_for_documents,
    get_document_source_types,
    mark_document_as_indexed_for_cc_pair__no_commit,
    update_docs_chunk_count__no_commit,
    update_docs_created_at__no_commit,
    update_docs_last_modified__no_commit,
    update_docs_updated_at__no_commit,
)
from onyx.db.document_set import fetch_document_sets_for_documents
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.index_attempt_metrics import safe_record_single_event_if_set
from onyx.db.index_attempt_metrics_models import IndexAttemptStage
from onyx.indexing.indexing_pipeline import (
    DocumentBatchPrepareContext,
    index_doc_batch_prepare,
)
from onyx.indexing.models import (
    BatchTransactionOpener,
    ChunkEnrichmentContext,
    DocAwareChunk,
    DocMetadataAwareIndexChunk,
    IndexChunk,
    IndexingBatchAdapter,
    UpdatableChunkData,
)
from onyx.redis.redis_hierarchy import (
    get_ancestors_from_node_id,
    get_ancestors_from_raw_id,
)

# no-direct-redis: allow hierarchy cache of the Celery indexing pipeline
from onyx.redis.redis_pool import get_redis_client
from onyx.utils.lease_heartbeat import LeaseHeartbeat
from onyx.utils.logger import setup_logger

logger = setup_logger()

_WRITE_LOCK_PREFIX = "document_index_write_lock"
_WRITE_LOCK_LEASE_S = 60
_WRITE_LOCK_RENEW_INTERVAL_S = 15
_WRITE_LOCK_WAIT_S = 90
_WRITE_LOCK_POLL_S = 0.2


class DocumentIndexingBatchAdapter(IndexingBatchAdapter):
    """Default adapter: handles DB prep, locking, metadata enrichment, and finalize.

    Keeps orchestration logic in the pipeline and side-effects in the adapter.
    Each phase opens its own short-lived session so no connection is held idle
    during the long embedding and document-index-write phases.
    """

    def __init__(
        self,
        connector_id: int,
        credential_id: int,
        tenant_id: str,
        index_attempt_metadata: IndexAttemptMetadata,
    ):
        self.connector_id = connector_id
        self.credential_id = credential_id
        self.tenant_id = tenant_id
        self._index_attempt_metadata = index_attempt_metadata

    @property
    def index_attempt_metadata(self) -> IndexAttemptMetadata:
        return self._index_attempt_metadata

    def prepare(
        self,
        documents: list[Document],
        ignore_time_skip: bool,
        index_to_secondary: bool,
        force_update: bool = False,
        skip_document_row_writes: bool = False,
    ) -> DocumentBatchPrepareContext | None:
        """Upsert docs, map CC pairs, return context or mark as indexed if no-op.

        Opens and closes its own short-lived session so the caller holds no
        connection after this method returns.
        """
        with get_session_with_current_tenant() as db_session:
            context = index_doc_batch_prepare(
                documents=documents,
                index_attempt_metadata=self.index_attempt_metadata,
                db_session=db_session,
                ignore_time_skip=ignore_time_skip,
                index_to_secondary=index_to_secondary,
                force_update=force_update,
                skip_document_row_writes=skip_document_row_writes,
            )

            if not context:
                # even though we didn't actually index anything, we should still
                # mark them as "completed" for the CC Pair in order to make the
                # counts match
                mark_document_as_indexed_for_cc_pair__no_commit(
                    connector_id=self.index_attempt_metadata.connector_id,
                    credential_id=self.index_attempt_metadata.credential_id,
                    document_ids=[doc.id for doc in documents],
                    db_session=db_session,
                )
            db_session.commit()

        return context

    @contextlib.contextmanager
    def lock_context(
        self, documents: list[Document]
    ) -> Generator[BatchTransactionOpener, None, None]:
        """Hold a cache lease on each document while the batch writes it, so
        two batches that share a document write it one after the other.

        Leases are taken in document id order, so batches cannot deadlock, and
        a background thread renews them. Each step opens its own short
        transaction, which commits only while the leases are still held.
        """
        cache = get_cache_backend(tenant_id=self.tenant_id)
        token = uuid4().hex.encode()
        keys = [
            f"{_WRITE_LOCK_PREFIX}:{document_id}"
            for document_id in sorted({document.id for document in documents})
        ]
        held: list[str] = []
        # Renews each lease from when it is taken, so one taken early cannot
        # expire while the batch waits for the next.
        heartbeat = LeaseHeartbeat(
            name=f"document index write of {len(keys)} documents",
            renew=lambda: all(
                cache.renew_if_value(key, token, _WRITE_LOCK_LEASE_S)
                for key in tuple(held)
            ),
            interval=_WRITE_LOCK_RENEW_INTERVAL_S,
            max_silence=_WRITE_LOCK_LEASE_S - _WRITE_LOCK_RENEW_INTERVAL_S,
            max_duration=None,
        )

        @contextlib.contextmanager
        def open_transaction() -> Generator[Session, None, None]:
            with get_session_with_current_tenant() as db_session:
                yield db_session
                if heartbeat.is_lost():
                    raise CacheLockLostError(
                        "The document write locks expired before the commit"
                    )
                db_session.commit()

        acquire_start = time.monotonic()
        try:
            with heartbeat:
                for key in keys:
                    while not cache.set_if_absent(key, token, ex=_WRITE_LOCK_LEASE_S):
                        if heartbeat.is_lost():
                            raise CacheLockLostError(
                                "A document write lock expired while the batch waited for the others"
                            )
                        if time.monotonic() - acquire_start >= _WRITE_LOCK_WAIT_S:
                            raise RuntimeError(
                                f"Timed out waiting for the write locks of documents: {keys}"
                            )
                        time.sleep(_WRITE_LOCK_POLL_S)
                    held.append(key)
                if heartbeat.is_lost():
                    raise CacheLockLostError(
                        "A document write lock expired while the batch waited for the others"
                    )
                acquire_ms = max(0, int((time.monotonic() - acquire_start) * 1000))
                yield open_transaction
        finally:
            for key in held:
                try:
                    cache.delete_if_value(key, token)
                except CACHE_TRANSIENT_ERRORS:
                    logger.warning(
                        "Could not release document write lock %s; it expires "
                        "with its lease",
                        key,
                        exc_info=True,
                    )
        safe_record_single_event_if_set(
            IndexAttemptStage.DOC_LOCK_ACQUIRE_WAIT,
            self.index_attempt_metadata.attempt_id,
            acquire_ms,
        )

    def prepare_enrichment(
        self,
        context: DocumentBatchPrepareContext,
        tenant_id: str,
        chunks: list[DocAwareChunk],
        db_session: Session,
    ) -> "DocumentChunkEnricher":
        """Do all DB lookups once and return a per-chunk enricher."""
        _enrich_start = time.monotonic()
        updatable_ids = [doc.id for doc in context.updatable_docs]
        # A concurrent delete would leave the written chunks with no row.
        missing_ids = set(updatable_ids) - filter_existing_document_ids(
            db_session, updatable_ids
        )
        if missing_ids:
            raise RuntimeError(
                f"Documents were deleted before the write: {missing_ids}"
            )

        doc_id_to_new_chunk_cnt: dict[str, int] = dict.fromkeys(updatable_ids, 0)
        for chunk in chunks:
            if chunk.source_document.id in doc_id_to_new_chunk_cnt:
                doc_id_to_new_chunk_cnt[chunk.source_document.id] += 1

        no_access = DocumentAccess.build(
            user_emails=[],
            user_groups=[],
            external_user_emails=[],
            external_user_group_ids=[],
            is_public=False,
        )

        enricher = DocumentChunkEnricher(
            doc_id_to_access_info=get_access_for_documents(
                document_ids=updatable_ids, db_session=db_session
            ),
            doc_id_to_document_set=dict(
                fetch_document_sets_for_documents(
                    document_ids=updatable_ids, db_session=db_session
                )
            ),
            doc_id_to_ancestor_ids=self._get_ancestor_ids_for_documents(
                context.updatable_docs, tenant_id, db_session
            ),
            doc_id_to_source_types=get_document_source_types(
                db_session=db_session,
                document_ids=updatable_ids,
            ),
            doc_id_to_cc_pair_ids=get_cc_pair_ids_for_documents(
                db_session=db_session,
                document_ids=updatable_ids,
            ),
            id_to_boost_map=context.id_to_boost_map,
            doc_id_to_previous_chunk_cnt=dict(
                fetch_chunk_counts_for_documents(
                    document_ids=updatable_ids,
                    db_session=db_session,
                )
            ),
            doc_id_to_new_chunk_cnt=dict(doc_id_to_new_chunk_cnt),
            no_access=no_access,
            tenant_id=tenant_id,
        )
        safe_record_single_event_if_set(
            IndexAttemptStage.ENRICHMENT_PREP,
            self.index_attempt_metadata.attempt_id,
            max(0, int((time.monotonic() - _enrich_start) * 1000)),
        )
        return enricher

    def _get_ancestor_ids_for_documents(
        self,
        documents: list[Document],
        tenant_id: str,
        db_session: Session,
    ) -> dict[str, list[int]]:
        """
        Get ancestor hierarchy node IDs for a batch of documents.

        Uses Redis cache for fast lookups - no DB calls are made unless
        there's a cache miss. Documents provide parent_hierarchy_raw_node_id
        directly from the connector.

        Returns a mapping from document_id to list of ancestor node IDs.
        """
        if not documents:
            return {}

        # no-direct-redis: allow hierarchy cache of the Celery indexing pipeline
        redis_client = get_redis_client(tenant_id=tenant_id)
        result: dict[str, list[int]] = {}

        for doc in documents:
            # The raw id first: resolving it refreshes the cache on a miss,
            # so it recovers an ancestry docfetching had to fall back on. Its
            # fallback is the SOURCE node, which reads here as a document that
            # really sits at the root. Only a document rebuilt from its stored
            # row has no raw id, and that one carries the resolved id instead.
            if (
                doc.parent_hierarchy_raw_node_id is None
                and doc.parent_hierarchy_node_id is not None
            ):
                ancestors = get_ancestors_from_node_id(
                    redis_client=redis_client,
                    source=doc.source,
                    node_id=doc.parent_hierarchy_node_id,
                    db_session=db_session,
                )
            else:
                ancestors = get_ancestors_from_raw_id(
                    redis_client=redis_client,
                    source=doc.source,
                    parent_hierarchy_raw_node_id=doc.parent_hierarchy_raw_node_id,
                    db_session=db_session,
                )
            result[doc.id] = ancestors

        return result

    def post_index(
        self,
        context: DocumentBatchPrepareContext,
        updatable_chunk_data: list[UpdatableChunkData],
        filtered_documents: list[Document],
        enrichment: ChunkEnrichmentContext,
        db_session: Session,
        index_to_secondary: bool,
        failed_document_ids: set[str],
    ) -> None:
        """Finalize DB updates, store plaintext, and mark docs as indexed."""
        updatable_ids = [doc.id for doc in context.updatable_docs]
        last_modified_ids = []
        ids_to_new_updated_at = {}
        ids_to_new_created_at = {}
        for doc in context.updatable_docs:
            last_modified_ids.append(doc.id)
            # doc_updated_at is the source's idea (on the other end of the connector)
            # of when the doc was last modified. It marks the version in the
            # PRESENT index, so a failed write keeps the old one and is
            # retried, and a FUTURE write does not set it: a FUTURE attempt
            # that fails before the swap leaves PRESENT with the old version.
            if (
                doc.doc_updated_at is not None
                and doc.id not in failed_document_ids
                and not index_to_secondary
            ):
                ids_to_new_updated_at[doc.id] = doc.doc_updated_at
            # doc_created_at is written to the index on this path; persist it so the
            # DB reflects that this doc's creation time is collected (the backfill
            # sweep keys off doc_created_at IS NULL).
            if doc.doc_created_at is not None:
                ids_to_new_created_at[doc.id] = doc.doc_created_at

        update_docs_updated_at__no_commit(
            ids_to_new_updated_at=ids_to_new_updated_at, db_session=db_session
        )

        update_docs_created_at__no_commit(
            ids_to_new_created_at=ids_to_new_created_at, db_session=db_session
        )

        update_docs_last_modified__no_commit(
            document_ids=last_modified_ids, db_session=db_session
        )

        # Only for documents the index actually took. A failed write left the
        # old chunks in place, so committing the new count would describe an
        # index state that does not exist - the same reason the content hash
        # below is written only for confirmed writes.
        update_docs_chunk_count__no_commit(
            document_ids=[i for i in updatable_ids if i not in failed_document_ids],
            doc_id_to_chunk_count=enrichment.doc_id_to_new_chunk_cnt,
            db_session=db_session,
        )

        # these documents can now be counted as part of the CC Pairs
        # document count, so we need to mark them as indexed
        # NOTE: even documents we skipped since they were already up
        # to date should be counted here in order to maintain parity
        # between CC Pair and index attempt counts
        mark_document_as_indexed_for_cc_pair__no_commit(
            connector_id=self.index_attempt_metadata.connector_id,
            credential_id=self.index_attempt_metadata.credential_id,
            document_ids=[doc.id for doc in filtered_documents],
            db_session=db_session,
        )

        # save the chunk boost components to postgres
        update_chunk_boost_components__no_commit(
            chunk_data=updatable_chunk_data, db_session=db_session
        )


class DocumentChunkEnricher(ChunkEnrichmentContext):
    """Pre-computed metadata for per-chunk enrichment of connector documents."""

    def __init__(
        self,
        doc_id_to_access_info: dict[str, DocumentAccess],
        doc_id_to_document_set: dict[str, list[str]],
        doc_id_to_ancestor_ids: dict[str, list[int]],
        doc_id_to_source_types: dict[str, tuple[DocumentSource, ...]],
        doc_id_to_cc_pair_ids: dict[str, list[int]],
        id_to_boost_map: dict[str, int],
        doc_id_to_previous_chunk_cnt: dict[str, int],
        doc_id_to_new_chunk_cnt: dict[str, int],
        no_access: DocumentAccess,
        tenant_id: str,
    ) -> None:
        self._doc_id_to_access_info = doc_id_to_access_info
        self._doc_id_to_document_set = doc_id_to_document_set
        self._doc_id_to_ancestor_ids = doc_id_to_ancestor_ids
        self._doc_id_to_source_types = doc_id_to_source_types
        self._doc_id_to_cc_pair_ids = doc_id_to_cc_pair_ids
        self._id_to_boost_map = id_to_boost_map
        self._no_access = no_access
        self._tenant_id = tenant_id
        self.doc_id_to_previous_chunk_cnt = doc_id_to_previous_chunk_cnt
        self.doc_id_to_new_chunk_cnt = doc_id_to_new_chunk_cnt

    def enrich_chunk(
        self, chunk: IndexChunk, score: float
    ) -> DocMetadataAwareIndexChunk:
        return DocMetadataAwareIndexChunk.from_index_chunk(
            index_chunk=chunk,
            access=self._doc_id_to_access_info.get(
                chunk.source_document.id, self._no_access
            ),
            document_sets=set(
                self._doc_id_to_document_set.get(chunk.source_document.id, [])
            ),
            user_project=[],
            personas=[],
            boost=(
                self._id_to_boost_map[chunk.source_document.id]
                if chunk.source_document.id in self._id_to_boost_map
                else DEFAULT_BOOST
            ),
            tenant_id=self._tenant_id,
            aggregated_chunk_boost_factor=score,
            ancestor_hierarchy_node_ids=self._doc_id_to_ancestor_ids[
                chunk.source_document.id
            ],
            source_types=self._doc_id_to_source_types.get(
                chunk.source_document.id,
                (chunk.source_document.source,),
            ),
            cc_pair_ids=self._doc_id_to_cc_pair_ids.get(chunk.source_document.id),
        )
