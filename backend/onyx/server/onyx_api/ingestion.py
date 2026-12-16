from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.cache.interface import CacheLockAcquisitionError
from onyx.configs.constants import DEFAULT_CC_PAIR_ID, PUBLIC_API_TAGS
from onyx.connectors.models import Document, IndexAttemptMetadata, TabularSection
from onyx.db.connector_credential_pair import (
    CCPairAccessLevel,
    get_cc_pair_ids_for_document,
    get_connector_credential_pair_from_id,
    verify_user_can_manage_all_cc_pairs,
    verify_user_has_access_to_cc_pair,
)
from onyx.db.document import (
    delete_documents_complete,
    get_document,
    get_documents_by_cc_pair,
    get_documents_for_update,
    get_ingestion_documents,
)
from onyx.db.engine.sql_engine import get_session, get_session_with_current_tenant
from onyx.db.enums import Permission
from onyx.db.models import User
from onyx.db.port_orphan_candidate import (
    delete_port_orphan_candidates_by_id,
    record_port_orphan_candidates_for_document,
)
from onyx.db.search_settings import (
    get_active_search_settings,
)
from onyx.db.usage import UsageType
from onyx.db.user_file import get_owned_file_ids, get_user_file_by_id
from onyx.document_index.factory import get_default_document_index
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.indexing.adapters.document_indexing_adapter import (
    DocumentIndexingBatchAdapter,
)
from onyx.indexing.document_write_lock import document_write_lock
from onyx.indexing.embedder import DefaultIndexingEmbedder
from onyx.indexing.indexing_pipeline import run_indexing_pipeline
from onyx.server.onyx_api.models import (
    DocMinimalInfo,
    IngestionDocument,
    IngestionResult,
)
from onyx.server.usage_limits import check_usage_and_raise, record_usage
from onyx.server.utils_vector_db import require_vector_db
from onyx.utils.logger import setup_logger
from shared_configs.configs import IS_PLAYGROUND, USAGE_LIMITS_ENABLED
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

# How long a delete request waits for an in-flight index write of the document.
_DELETE_WRITE_LOCK_WAIT_S = 30

MISSING_CC_PAIR_ID_WARNING = (
    "The request has no cc_pair_id, so Onyx uses the default "
    "connector-credential pair, which is public to every user. A later release "
    "will require cc_pair_id."
)

# not using /api to avoid confusion with nginx api path routing
router = APIRouter(prefix="/onyx-api", tags=PUBLIC_API_TAGS)


@router.get("/connector-docs/{cc_pair_id}")
def get_docs_by_connector_credential_pair(
    cc_pair_id: int,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> list[DocMinimalInfo]:
    if not verify_user_has_access_to_cc_pair(
        cc_pair_id, db_session, user, CCPairAccessLevel.OPERATE
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Connection not found for current user's permissions",
        )

    db_docs = get_documents_by_cc_pair(cc_pair_id=cc_pair_id, db_session=db_session)
    return [
        DocMinimalInfo(
            document_id=doc.id,
            semantic_id=doc.semantic_id,
            link=doc.link,
        )
        for doc in db_docs
    ]


@router.get("/ingestion")
def get_ingestion_docs(
    _: User = Depends(require_permission(Permission.MANAGE_CONNECTORS)),
    db_session: Session = Depends(get_session),
) -> list[DocMinimalInfo]:
    # no allow_scope: lists every ingested doc org-wide, which no group scope can bound
    db_docs = get_ingestion_documents(db_session)
    return [
        DocMinimalInfo(
            document_id=doc.id,
            semantic_id=doc.semantic_id,
            link=doc.link,
        )
        for doc in db_docs
    ]


@router.post("/ingestion", dependencies=[Depends(require_vector_db)])
def upsert_ingestion_doc(
    doc_info: IngestionDocument,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> IngestionResult:
    tenant_id = get_current_tenant_id()

    if doc_info.document.file_id is not None:
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "file_id may not be set on an ingested document",
        )
    for section in doc_info.document.sections:
        if isinstance(section, TabularSection):
            raise OnyxError(
                OnyxErrorCode.VALIDATION_ERROR,
                "Sections referencing file store content are not supported",
            )

    image_file_ids = {
        section.image_file_id
        for section in doc_info.document.sections
        if section.image_file_id is not None
    }
    if (
        image_file_ids
        and get_owned_file_ids(image_file_ids, user.id, db_session) != image_file_ids
    ):
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Image references must identify files uploaded by the current user",
        )

    doc_info.document.from_ingestion_api = True

    if doc_info.document.doc_updated_at is None:
        doc_info.document.doc_updated_at = datetime.now(tz=timezone.utc)

    document = Document.from_base(doc_info.document)

    uses_default_cc_pair = not doc_info.cc_pair_id
    target_cc_pair_id = doc_info.cc_pair_id or DEFAULT_CC_PAIR_ID
    cc_pair = get_connector_credential_pair_from_id(
        db_session=db_session,
        cc_pair_id=target_cc_pair_id,
    )
    if cc_pair is None:
        raise OnyxError(
            OnyxErrorCode.CONNECTOR_NOT_FOUND,
            "Connector-Credential Pair specified does not exist",
        )

    # GATE 2: the default pair is public, so a scoped manager cannot ingest into it
    if not verify_user_has_access_to_cc_pair(
        target_cc_pair_id, db_session, user, CCPairAccessLevel.EDIT
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Connection not found for current user's permissions",
        )

    # GATE 2 on every pair serving this id — the upsert rewrites the shared doc row and
    # replaces its chunks. Must run before the pipeline, which adds the target as owner.
    existing_cc_pair_ids = get_cc_pair_ids_for_document(db_session, document.id)
    if existing_cc_pair_ids and not verify_user_can_manage_all_cc_pairs(
        existing_cc_pair_ids, db_session, user, CCPairAccessLevel.EDIT
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Connection not found for current user's permissions",
        )

    # a user file has no doc row or cc_pair link, so the gate above sees an empty set
    # and would let this replace its chunks. get_user_file_by_id raises on a non-uuid
    try:
        posted_user_file_id: UUID | None = UUID(document.id)
    except ValueError:
        posted_user_file_id = None
    if posted_user_file_id is not None and get_user_file_by_id(
        posted_user_file_id, db_session
    ):
        raise OnyxError(
            OnyxErrorCode.VALIDATION_ERROR,
            "Document ID is reserved for a user file",
        )

    # Logged before the writes: a failed secondary write can leave the document
    # public in the primary index.
    if uses_default_cc_pair:
        logger.warning(
            "Ingestion request without cc_pair_id: writing document %s to the "
            "default connector-credential pair, which is public.",
            document.id,
        )

    # On the playground, documents pushed here count against the chunk limit, as
    # connector indexing does. Cloud does not count them yet.
    count_chunks = IS_PLAYGROUND and USAGE_LIMITS_ENABLED
    if count_chunks:
        _check_chunk_limit(db_session, tenant_id)

    # Index into the primary and, while one is building, the secondary index.
    # Embedder, index and settings id of each write come from the same settings
    # row: a swap between two lookups would pair one model's embedder with
    # another model's index.
    active_search_settings = get_active_search_settings(db_session)
    document_index = get_default_document_index(active_search_settings.primary, None)
    index_embedding_model = DefaultIndexingEmbedder.from_db_search_settings(
        search_settings=active_search_settings.primary
    )

    adapter = DocumentIndexingBatchAdapter(
        connector_id=cc_pair.connector_id,
        credential_id=cc_pair.credential_id,
        tenant_id=tenant_id,
        index_attempt_metadata=IndexAttemptMetadata(
            connector_id=cc_pair.connector_id,
            credential_id=cc_pair.credential_id,
        ),
    )

    indexing_pipeline_result = run_indexing_pipeline(
        embedder=index_embedding_model,
        document_index=document_index,
        ignore_time_skip=True,
        db_session=db_session,
        tenant_id=tenant_id,
        document_batch=[document],
        adapter=adapter,
        written_search_settings_id=active_search_settings.primary.id,
    )

    if count_chunks and indexing_pipeline_result.total_chunks > 0:
        _count_ingested_chunks(tenant_id, indexing_pipeline_result.total_chunks)

    # If there's a secondary index being built, index the doc but don't use it for return here
    sec_search_settings = active_search_settings.secondary
    if sec_search_settings is not None:
        new_index_embedding_model = DefaultIndexingEmbedder.from_db_search_settings(
            search_settings=sec_search_settings
        )
        sec_document_index = get_default_document_index(sec_search_settings, None)

        run_indexing_pipeline(
            embedder=new_index_embedding_model,
            document_index=sec_document_index,
            ignore_time_skip=True,
            # FUTURE write: skip content_hash dedup, else the primary run's hash
            # suppresses this into a no-op.
            index_to_secondary=True,
            db_session=db_session,
            tenant_id=tenant_id,
            document_batch=[document],
            adapter=adapter,
            written_search_settings_id=sec_search_settings.id,
        )

    return IngestionResult(
        document_id=document.id,
        already_existed=indexing_pipeline_result.new_docs == 0,
        warnings=[MISSING_CC_PAIR_ID_WARNING] if uses_default_cc_pair else [],
    )


def _check_chunk_limit(db_session: Session, tenant_id: str) -> None:
    """Refuse the document if the tenant's chunk allowance is used up. At least
    one chunk is about to be added, so a tenant exactly at the limit refuses."""
    check_usage_and_raise(
        db_session=db_session,
        usage_type=UsageType.CHUNKS_INDEXED,
        tenant_id=tenant_id,
        pending_amount=1,
    )


def _count_ingested_chunks(tenant_id: str, chunks: int) -> None:
    """Add ingested chunks to the tenant's chunk usage. A failure is logged and
    does not fail the request: the document is already in the primary index,
    and the secondary write must still run, as in connector indexing."""
    try:
        with get_session_with_current_tenant() as usage_db_session:
            record_usage(
                db_session=usage_db_session,
                usage_type=UsageType.CHUNKS_INDEXED,
                amount=chunks,
                tenant_id=tenant_id,
            )
            usage_db_session.commit()
    except Exception:
        logger.exception("Failed to count ingested chunks for tenant %s", tenant_id)


@router.delete("/ingestion/{document_id}", dependencies=[Depends(require_vector_db)])
def delete_ingestion_doc(
    document_id: str,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> None:
    # The write lock is held from the checks on, so a concurrent index write of
    # the document cannot change what they read before the delete.
    try:
        with document_write_lock(
            get_current_tenant_id(), [document_id], wait_s=_DELETE_WRITE_LOCK_WAIT_S
        ) as confirm_held:
            document = get_document(document_id=document_id, db_session=db_session)
            if document is None:
                raise OnyxError(OnyxErrorCode.DOCUMENT_NOT_FOUND, "Document not found")

            if not document.from_ingestion_api:
                raise OnyxError(
                    OnyxErrorCode.VALIDATION_ERROR,
                    "Document was not created via the ingestion API",
                )

            # GATE 2 on every owning pair — one is not enough to drop a doc another group serves
            if not verify_user_can_manage_all_cc_pairs(
                get_cc_pair_ids_for_document(db_session, document_id),
                db_session,
                user,
                CCPairAccessLevel.EDIT,
            ):
                raise OnyxError(
                    OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
                    "Connection not found for current user's permissions",
                )

            active_search_settings = get_active_search_settings(db_session)

            # If a port is filling a target index, record this delete before the index delete
            # below so a racing create-only copy that resurrects the doc is swept back out.
            recorded_ids = record_port_orphan_candidates_for_document(
                db_session,
                document_id,
                active_search_settings.primary,
                active_search_settings.secondary,
            )
            # End the read transaction too, so none stays open across the index delete.
            confirm_held()
            db_session.commit()

            document_index = get_default_document_index(
                active_search_settings.primary,
                active_search_settings.secondary,
            )
            try:
                document_index.delete(
                    document_id,
                    chunk_count=document.chunk_count,
                )
                get_documents_for_update([document_id], db_session)
                confirm_held()
                delete_documents_complete(db_session, [document_id])
            except Exception:
                # A failed DB delete leaves the session aborted; roll back before the candidate
                # cleanup or it raises and masks the real error. The doc stays live (no retry here),
                # so drop only the rows this call inserted to keep the sweep off its live chunks.
                db_session.rollback()
                if recorded_ids:
                    delete_port_orphan_candidates_by_id(db_session, recorded_ids)
                    db_session.commit()
                raise
    except CacheLockAcquisitionError as e:
        raise OnyxError(
            OnyxErrorCode.CONFLICT, "The document is being indexed. Retry the delete."
        ) from e
