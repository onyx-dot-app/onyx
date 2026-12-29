import contextlib
import time
from collections.abc import Generator

from sqlalchemy.orm import Session

from onyx.access.access import get_access_for_documents
from onyx.access.models import DocumentAccess
from onyx.configs.constants import DEFAULT_BOOST, DocumentSource
from onyx.connectors.models import Document, IndexAttemptMetadata
from onyx.db.chunk import update_chunk_boost_components__no_commit
from onyx.db.connector_credential_pair import get_connector_credential_pair
from onyx.db.document import (
    fetch_chunk_counts_for_documents,
    filter_existing_document_ids,
    get_cc_pair_ids_for_documents,
    get_document_source_types,
    lock_documents__no_commit,
    mark_document_as_indexed_for_cc_pair__no_commit,
    mark_documents_as_modified__no_commit,
    update_docs_chunk_count__no_commit,
    update_docs_created_at__no_commit,
    update_docs_last_modified__no_commit,
    update_docs_updated_at__no_commit,
)
from onyx.db.document_set import fetch_document_sets_for_documents
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import CCPairRole
from onyx.db.hierarchy import get_document_parent_hierarchy_node_ids
from onyx.db.index_attempt_metrics import safe_record_single_event_if_set
from onyx.db.index_attempt_metrics_models import IndexAttemptStage
from onyx.indexing.document_write_lock import document_write_lock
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
from onyx.utils.logger import setup_logger

logger = setup_logger()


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
        """Hold the write lock of each document while the batch writes it.

        Each step opens its own short transaction, which commits only after
        the locks are confirmed. When the batch fails after its first step,
        the documents are marked modified, so the metadata sync rewrites the
        access of any chunks the write left behind.
        """
        document_ids = [document.id for document in documents]
        committed_steps = 0
        acquire_start = time.monotonic()
        with document_write_lock(self.tenant_id, document_ids) as confirm_held:
            safe_record_single_event_if_set(
                IndexAttemptStage.DOC_LOCK_ACQUIRE_WAIT,
                self.index_attempt_metadata.attempt_id,
                max(0, int((time.monotonic() - acquire_start) * 1000)),
            )

            @contextlib.contextmanager
            def open_transaction() -> Generator[Session, None, None]:
                nonlocal committed_steps
                with get_session_with_current_tenant() as db_session:
                    yield db_session
                    confirm_held()
                    db_session.commit()
                committed_steps += 1

            try:
                yield open_transaction
            except Exception:
                if committed_steps:
                    try:
                        with get_session_with_current_tenant() as db_session:
                            mark_documents_as_modified__no_commit(
                                document_ids, db_session
                            )
                            db_session.commit()
                    except Exception:
                        logger.exception(
                            "Could not mark the documents of a failed batch modified"
                        )
                raise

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
                context.updatable_docs,
                tenant_id,
                db_session,
                stored_parent_ids=self._kept_parent_ids(db_session, updatable_ids),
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

    def _kept_parent_ids(
        self, db_session: Session, document_ids: list[str]
    ) -> dict[str, int | None]:
        """For a personal index USER pair, the stored parent of each document:
        ``upsert_documents`` keeps it (``keep_existing_parent``), so the
        index must take its ancestors from it too, not from the listing.
        Empty for any other pair."""
        cc_pair = get_connector_credential_pair(
            db_session,
            self.index_attempt_metadata.connector_id,
            self.index_attempt_metadata.credential_id,
        )
        if cc_pair is None or cc_pair.role != CCPairRole.USER:
            return {}
        return get_document_parent_hierarchy_node_ids(db_session, document_ids)

    def _get_ancestor_ids_for_documents(
        self,
        documents: list[Document],
        tenant_id: str,
        db_session: Session,
        stored_parent_ids: dict[str, int | None],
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
            stored_parent_id = stored_parent_ids.get(doc.id)
            if stored_parent_id is not None:
                result[doc.id] = get_ancestors_from_node_id(
                    redis_client=redis_client,
                    source=doc.source,
                    node_id=stored_parent_id,
                    db_session=db_session,
                )
                continue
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

        # For all the row writes below, and those of the caller.
        lock_documents__no_commit(db_session, updatable_ids)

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
