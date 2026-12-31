import datetime
import time
from uuid import UUID

from celery import Celery, Task, shared_task
from redis.lock import Lock as RedisLock

from onyx.access.access import build_access_for_user_files
from onyx.access.models import DocumentAccess
from onyx.background.celery.apps.app_base import task_logger
from onyx.background.celery.celery_redis import (
    celery_get_broker_client,
    celery_get_queue_length,
)
from onyx.background.celery.tasks.shared.embedding_provider_pause import (
    check_refused_embedding_provider,
    embedding_provider_is_paused,
    is_provider_rate_limit,
    pause_embedding_provider,
)
from onyx.background.celery.tasks.user_file_processing.transient_errors import (
    is_transient_error,
)
from onyx.background.task_utils import send_user_file_delete_task
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import (
    CACHE_TRANSIENT_ERRORS,
    CacheLockAcquisitionError,
    CacheLockLostError,
)
from onyx.cache.lease import cache_lease
from onyx.chat.incognito import (
    sweep_incognito_generated_files,
    sweep_stale_incognito_user_files,
)
from onyx.chat.incognito_context import retry_incognito_teardowns
from onyx.configs.app_configs import (
    DISABLE_VECTOR_DB,
    EMBEDDING_RATE_LIMIT_MAX_WAIT_SECONDS,
)
from onyx.configs.constants import (
    CELERY_GENERIC_BEAT_LOCK_TIMEOUT,
    CELERY_USER_FILE_DELETE_TASK_EXPIRES,
    CELERY_USER_FILE_PROCESSING_TASK_EXPIRES,
    CELERY_USER_FILE_PROJECT_SYNC_LOCK_TIMEOUT,
    CELERY_USER_FILE_PROJECT_SYNC_TASK_EXPIRES,
    USER_FILE_DELETE_MAX_QUEUE_DEPTH,
    USER_FILE_PROCESSING_MAX_ATTEMPTS,
    USER_FILE_PROCESSING_MAX_QUEUE_DEPTH,
    USER_FILE_PROJECT_SYNC_MAX_QUEUE_DEPTH,
    DocumentSource,
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
    OnyxRedisLocks,
)
from onyx.connectors.file.connector import LocalFileConnector
from onyx.connectors.models import Document, HierarchyNode
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import UserFileStatus
from onyx.db.models import SearchSettings, UserFile
from onyx.db.port_attempt import port_backfill_has_pending_work
from onyx.db.port_orphan_candidate import record_port_orphan_candidates_for_user_file
from onyx.db.search_settings import (
    active_secondary_port_target,
    get_active_search_settings,
    get_active_search_settings_list,
    get_search_settings_by_id,
)
from onyx.db.user_file import (
    add_user_file__no_commit,
    consume_user_file_processing_attempt,
    delete_user_file__no_commit,
    end_user_file_pickup,
    fetch_user_file_ids_by_status,
    fetch_user_file_ids_needing_sync,
    fetch_user_files_with_access_relationships,
    get_user_file_by_pk,
    lock_user_file_statuses,
    mark_user_file_needs_project_sync,
    mark_user_file_reconcile_pending,
    return_user_file_pickup,
)
from onyx.document_index.factory import get_default_document_index
from onyx.document_index.interfaces import (
    DocumentIndex,
    MetadataUpdateRequest,
    SecondaryIndexDocumentMissingError,
)
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.staging import (
    build_tracking_raw_file_callback,
    delete_files_best_effort,
)
from onyx.file_store.utils import (
    store_user_file_plaintext,
    user_file_id_to_plaintext_file_name,
)
from onyx.indexing.adapters.user_file_indexing_adapter import (
    UserFileDeletingSkip,
    UserFileIndexingAdapter,
    UserFilePickupSupersededSkip,
)
from onyx.indexing.document_write_lock import document_write_lock
from onyx.indexing.embedder import DefaultIndexingEmbedder
from onyx.indexing.indexing_pipeline import (
    IndexingPipelineResult,
    run_indexing_pipeline,
)
from onyx.natural_language_processing.embedding_rate_limit import (
    USER_FILE_MAX_PROVIDER_WAIT_SECONDS,
)
from onyx.redis.redis_pool import get_redis_client
from onyx.redis.tenant_redis_client import TenantRedisClient
from onyx.server.features.suggested_questions.scheduling import (
    request_refresh_for_new_documents,
)
from onyx.utils.variable_functionality import global_version

# How long a delete or a project sync waits for an indexing write of the file.
_USER_FILE_WRITE_LOCK_WAIT_S = 30


# Waits after the first and the second pickup that failed with an error that can
# pass. The pickups then cover an outage of about 6 minutes.
_RETRY_DELAYS_S = (60, 5 * 60)


def _as_uuid(value: str | UUID) -> UUID:
    """Return a UUID, accepting either a UUID or a string-like value."""
    return value if isinstance(value, UUID) else UUID(str(value))


def _user_file_lock_key(user_file_id: str | UUID) -> str:
    return f"{OnyxRedisLocks.USER_FILE_PROCESSING_LOCK_PREFIX}:{user_file_id}"


def _user_file_queued_key(user_file_id: str | UUID) -> str:
    """Key that exists while a process_single_user_file task is sitting in the queue.

    The beat generator sets this with a TTL equal to CELERY_USER_FILE_PROCESSING_TASK_EXPIRES
    before enqueuing and the worker deletes it as its first action.  This prevents
    the beat from adding duplicate tasks for files that already have a live task
    in flight.
    """
    return f"{OnyxRedisLocks.USER_FILE_QUEUED_PREFIX}:{user_file_id}"


def _user_file_retry_wait_key(user_file_id: str | UUID) -> str:
    """Key that exists while a file waits after a pickup that failed for a moment.
    Each pickup obeys it, also one whose task was queued before the failure. It
    expires, and a lost key only ends the wait early."""
    return f"{OnyxRedisLocks.USER_FILE_RETRY_WAIT_PREFIX}:{user_file_id}"


def user_file_project_sync_lock_key(user_file_id: str | UUID) -> str:
    return f"{OnyxRedisLocks.USER_FILE_PROJECT_SYNC_LOCK_PREFIX}:{user_file_id}"


def _user_file_project_sync_queued_key(user_file_id: str | UUID) -> str:
    return f"{OnyxRedisLocks.USER_FILE_PROJECT_SYNC_QUEUED_PREFIX}:{user_file_id}"


def _user_file_delete_lock_key(user_file_id: str | UUID) -> str:
    return f"{OnyxRedisLocks.USER_FILE_DELETE_LOCK_PREFIX}:{user_file_id}"


def _user_file_delete_queued_key(user_file_id: str | UUID) -> str:
    """Key that exists while a delete_single_user_file task is sitting in the queue.

    The beat generator sets this with a TTL equal to CELERY_USER_FILE_DELETE_TASK_EXPIRES
    before enqueuing and the worker deletes it as its first action.  This prevents
    the beat from adding duplicate tasks for files that already have a live task
    in flight.
    """
    return f"{OnyxRedisLocks.USER_FILE_DELETE_QUEUED_PREFIX}:{user_file_id}"


def get_user_file_project_sync_queue_depth(celery_app: Celery) -> int:
    redis_celery = celery_get_broker_client(celery_app)
    return celery_get_queue_length(
        OnyxCeleryQueues.USER_FILE_PROJECT_SYNC, redis_celery
    )


def enqueue_user_file_project_sync_task(
    *,
    celery_app: Celery,
    redis_client: TenantRedisClient,
    user_file_id: str | UUID,
    tenant_id: str,
    priority: OnyxCeleryPriority = OnyxCeleryPriority.HIGH,
) -> bool:
    """Enqueue a project-sync task if no matching queued task already exists."""
    queued_key = _user_file_project_sync_queued_key(user_file_id)

    queued_guard_set = redis_client.set(
        queued_key,
        1,
        nx=True,
        ex=CELERY_USER_FILE_PROJECT_SYNC_TASK_EXPIRES,
    )
    if not queued_guard_set:
        return False

    try:
        celery_app.send_task(
            OnyxCeleryTask.PROCESS_SINGLE_USER_FILE_PROJECT_SYNC,
            kwargs={"user_file_id": str(user_file_id), "tenant_id": tenant_id},
            queue=OnyxCeleryQueues.USER_FILE_PROJECT_SYNC,
            priority=priority,
            expires=CELERY_USER_FILE_PROJECT_SYNC_TASK_EXPIRES,
        )
    except Exception:
        redis_client.delete(queued_key)
        raise

    return True


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CHECK_FOR_USER_FILE_PROCESSING,
    soft_time_limit=300,
    bind=True,
    ignore_result=True,
)
def check_user_file_processing(self: Task, *, tenant_id: str) -> None:
    """Scan for user files with PROCESSING status and enqueue per-file tasks.

    Three mechanisms prevent queue runaway:

    1. **Queue depth backpressure** – if the broker queue already has more than
       USER_FILE_PROCESSING_MAX_QUEUE_DEPTH items we skip this beat cycle
       entirely.  Workers are clearly behind; adding more tasks would only make
       the backlog worse.

    2. **Per-file queued guard** – before enqueuing a task we set a short-lived
       Redis key (TTL = CELERY_USER_FILE_PROCESSING_TASK_EXPIRES).  If that key
       already exists the file already has a live task in the queue, so we skip
       it.  The worker deletes the key the moment it picks up the task so the
       next beat cycle can re-enqueue if the file is still PROCESSING.

    3. **Task expiry** – every enqueued task carries an `expires` value equal to
       CELERY_USER_FILE_PROCESSING_TASK_EXPIRES.  If a task is still sitting in
       the queue after that deadline, Celery discards it without touching the DB.
       This is a belt-and-suspenders defence: even if the guard key is lost (e.g.
       Redis restart), stale tasks evict themselves rather than piling up forever.
    """
    task_logger.info("check_user_file_processing - Starting")

    redis_client = get_redis_client(tenant_id=tenant_id)
    lock: RedisLock = redis_client.lock(
        OnyxRedisLocks.USER_FILE_PROCESSING_BEAT_LOCK,
        timeout=CELERY_GENERIC_BEAT_LOCK_TIMEOUT,
    )

    # Do not overlap generator runs
    if not lock.acquire(blocking=False):
        return None

    enqueued = 0
    skipped_guard = 0
    try:
        r_celery = celery_get_broker_client(self.app)
        queue_len = celery_get_queue_length(
            OnyxCeleryQueues.USER_FILE_PROCESSING, r_celery
        )
        if queue_len > USER_FILE_PROCESSING_MAX_QUEUE_DEPTH:
            task_logger.warning(
                f"check_user_file_processing - Queue depth {queue_len} exceeds "
                f"{USER_FILE_PROCESSING_MAX_QUEUE_DEPTH}, skipping enqueue for "
                f"tenant={tenant_id}"
            )
            return None

        with get_session_with_current_tenant() as db_session:
            user_file_ids = fetch_user_file_ids_by_status(
                db_session, UserFileStatus.PROCESSING
            )

        for user_file_id in user_file_ids:
            queued_key = _user_file_queued_key(user_file_id)
            guard_set = redis_client.set(
                queued_key,
                1,
                ex=CELERY_USER_FILE_PROCESSING_TASK_EXPIRES,
                nx=True,
            )
            if not guard_set:
                skipped_guard += 1
                continue

            # --- Protection 3: task expiry ---
            # If task submission fails, clear the guard immediately so the
            # next beat cycle can retry enqueuing this file.
            try:
                self.app.send_task(
                    OnyxCeleryTask.PROCESS_SINGLE_USER_FILE,
                    kwargs={
                        "user_file_id": str(user_file_id),
                        "tenant_id": tenant_id,
                    },
                    queue=OnyxCeleryQueues.USER_FILE_PROCESSING,
                    priority=OnyxCeleryPriority.HIGH,
                    expires=CELERY_USER_FILE_PROCESSING_TASK_EXPIRES,
                )
            except Exception:
                redis_client.delete(queued_key)
                raise
            enqueued += 1

    finally:
        if lock.owned():
            lock.release()

    task_logger.info(
        f"check_user_file_processing - Enqueued {enqueued} skipped_guard={skipped_guard} tasks for tenant={tenant_id}"
    )
    return None


def _process_user_file_without_vector_db(
    user_file_id: str | UUID,
    documents: list[Document],
    pickup: int | None = None,
) -> None:
    """Process a user file when the vector DB is disabled.

    Extracts raw text and computes a token count, stores the plaintext in
    the file store, and marks the file as COMPLETED.  Skips embedding and
    the indexing pipeline entirely.

    Opens its own short DB session only for the final status write, so the
    caller does not need to hold a session open during the text/token work.
    """
    from onyx.llm.factory import get_default_llm, get_llm_tokenizer_encode_func

    user_file_uuid = _as_uuid(user_file_id)

    text_parts: list[str] = []
    for doc in documents:
        for section in doc.sections:
            text = section.materialize_text()
            if text:
                text_parts.append(text)
    combined_text = " ".join(text_parts)

    try:
        llm = get_default_llm()
        encode = get_llm_tokenizer_encode_func(llm)
        token_count: int | None = len(encode(combined_text))
    except Exception:
        task_logger.warning(
            f"_process_user_file_without_vector_db - Failed to compute token count for {user_file_uuid}, falling back to None"
        )
        token_count = None

    store_user_file_plaintext(
        user_file_id=user_file_uuid,
        plaintext_content=combined_text,
    )

    # Short session only for the status write
    with get_session_with_current_tenant() as db_session:
        uf = get_user_file_by_pk(db_session, user_file_uuid)
        if uf is None:
            return
        if pickup is not None and uf.processing_attempts != pickup:
            raise UserFilePickupSupersededSkip("a later pickup of the file started")
        if uf.status != UserFileStatus.DELETING:
            uf.status = UserFileStatus.COMPLETED
        uf.token_count = token_count
        uf.chunk_count = 0  # no chunks without vector DB
        uf.last_project_sync_at = datetime.datetime.now(datetime.timezone.utc)
        add_user_file__no_commit(db_session, uf)
        db_session.commit()

    task_logger.info(
        f"_process_user_file_without_vector_db - Completed id={user_file_uuid} tokens={token_count}"
    )


def _load_user_file_documents(
    user_file_id: str,
    file_id: str,
    file_name: str | None,
    tenant_id: str,
) -> tuple[list[Document], list[str]]:
    """Parse a user file's blob into indexable Documents (id/source stamped), plus the ids of
    any CSVs staged for tabular sections — the caller reaps them after indexing reads them. A
    load failure reaps its own staged files before re-raising (the caller gets no id list)."""
    connector = LocalFileConnector(
        file_locations=[file_id],
        file_names=[file_name] if file_name else None,
    )
    connector.load_credentials({})
    # User files keep their spreadsheet content regardless of the setting.
    connector.skip_spreadsheet_content = False
    connector.fail_on_error = True

    # User files aren't attempt-scoped, so the docfetching staging reapers don't cover them.
    staging_callback, staged_csv_ids = build_tracking_raw_file_callback(
        metadata={"user_file_id": str(user_file_id), "tenant_id": tenant_id}
    )
    connector.set_raw_file_callback(staging_callback)

    documents: list[Document] = []
    try:
        for batch in connector.load_from_state():
            documents.extend(
                [doc for doc in batch if not isinstance(doc, HierarchyNode)]
            )
    except Exception:
        delete_files_best_effort(
            staged_csv_ids,
            context=f"user-file load-failure staging cleanup uf={user_file_id}",
        )
        raise

    for document in documents:
        document.id = str(user_file_id)
        document.source = DocumentSource.USER_FILE
    return documents, staged_csv_ids


def _process_user_file_with_indexing(
    user_file_id: str,
    documents: list[Document],
    tenant_id: str,
    pickup: int | None = None,
) -> None:
    """Process a user file through the full indexing pipeline (vector DB path).

    Reads its setup in a short session and holds none during the pipeline,
    which locks the file's row only around its own DB reads and writes.
    """
    with get_session_with_current_tenant() as db_session:
        user_file = get_user_file_by_pk(db_session, _as_uuid(user_file_id))
        if user_file is None or user_file.status == UserFileStatus.DELETING:
            task_logger.info(
                f"_process_user_file_with_indexing - user file {user_file_id} is gone or "
                "being deleted; skipping indexing (the delete owns removal)"
            )
            return
        search_settings_list = get_active_search_settings_list(db_session)
        current_search_settings = next(
            (ss for ss in search_settings_list if ss.status.is_current()),
            None,
        )
        if current_search_settings is None:
            raise RuntimeError(
                f"_process_user_file_with_indexing - No current search settings found for tenant={tenant_id}"
            )
        embedding_model = DefaultIndexingEmbedder.from_db_search_settings(
            search_settings=current_search_settings,
            max_provider_wait_seconds=USER_FILE_MAX_PROVIDER_WAIT_SECONDS,
        )
        document_index = get_default_document_index(current_search_settings, None)
        written_search_settings_id = current_search_settings.id

    index_pipeline_result: IndexingPipelineResult | None = None
    try:
        index_pipeline_result = run_indexing_pipeline(
            embedder=embedding_model,
            document_index=document_index,
            ignore_time_skip=True,
            tenant_id=tenant_id,
            document_batch=documents,
            adapter=UserFileIndexingAdapter(tenant_id=tenant_id, pickup=pickup),
            written_search_settings_id=written_search_settings_id,
        )
    except UserFileDeletingSkip:
        pass
    # The pipeline holds no row lock during the write, so a delete can finish
    # before the write lands. Remove what the write may have added.
    with get_session_with_current_tenant() as db_session:
        user_file = get_user_file_by_pk(db_session, _as_uuid(user_file_id))
        deleting = user_file is None or user_file.status == UserFileStatus.DELETING
    if deleting or index_pipeline_result is None:
        task_logger.info(
            f"_process_user_file_with_indexing - user file {user_file_id} began "
            "deleting mid-indexing; removing its index chunks and plaintext"
        )
        document_index.delete(user_file_id)
        get_default_file_store().delete_file(
            user_file_id_to_plaintext_file_name(_as_uuid(user_file_id)),
            error_on_missing=False,
        )
        return

    task_logger.info(
        f"_process_user_file_with_indexing - Indexing pipeline completed ={index_pipeline_result}"
    )

    if (
        index_pipeline_result.failures
        or index_pipeline_result.total_docs != len(documents)
        or index_pipeline_result.total_chunks == 0
    ):
        cause = next(
            (f.exception for f in index_pipeline_result.failures if f.exception), None
        )
        if isinstance(cause, CacheLockLostError):
            raise cause
        raise RuntimeError(
            f"Indexing pipeline failed for user file {user_file_id}"
        ) from cause

    request_refresh_for_new_documents(tenant_id)
    _dual_write_new_file_to_secondary(user_file_id, documents, tenant_id)


def _index_user_file_to_secondary(
    user_file_id: str,
    documents: list[Document],
    secondary: SearchSettings,
    tenant_id: str,
) -> None:
    """Index one user file into the secondary (reindex-port target) index, re-embedding with
    its model. `index_to_secondary=True` makes the adapter skip the terminal side-effects the
    PRESENT pass already applied. Raises on an incomplete write; the caller owns the flag."""
    with get_session_with_current_tenant() as db_session:
        # Callers resolve `secondary` in a separate, already-closed session, so it arrives
        # detached. Re-bind before from_db_search_settings reads its cloud_provider-backed
        # properties (api_key/api_url/api_version/deployment_name), which would otherwise
        # lazy-load and raise DetachedInstanceError.
        bound_secondary = get_search_settings_by_id(db_session, secondary.id)
        if bound_secondary is None:
            raise RuntimeError(
                f"secondary search settings gone for user file {user_file_id}"
            )
        # Don't resurrect a file already being deleted into the target index — the delete
        # owns removing it, and the port orphan sweep can't remove these non-port chunks.
        # (the adapter's row lock re-checks, and the re-read after the write removes
        # what a write that raced a delete added.)
        user_file = get_user_file_by_pk(db_session, _as_uuid(user_file_id))
        if user_file is None or user_file.status == UserFileStatus.DELETING:
            task_logger.info(
                f"_index_user_file_to_secondary - user file {user_file_id} is gone or "
                "being deleted; skipping secondary write"
            )
            return
        embedder = DefaultIndexingEmbedder.from_db_search_settings(
            search_settings=bound_secondary,
            max_provider_wait_seconds=USER_FILE_MAX_PROVIDER_WAIT_SECONDS,
        )
        document_index = get_default_document_index(bound_secondary, None)

    result: IndexingPipelineResult | None = None
    try:
        result = run_indexing_pipeline(
            embedder=embedder,
            document_index=document_index,
            ignore_time_skip=True,
            # skip the content_hash gate, else the PRESENT run's hash no-ops this write
            index_to_secondary=True,
            tenant_id=tenant_id,
            document_batch=documents,
            adapter=UserFileIndexingAdapter(tenant_id=tenant_id),
            written_search_settings_id=secondary.id,
        )
    except UserFileDeletingSkip:
        pass
    # The write ran without the row lock, so a delete can finish before it lands.
    # Remove what it may have added, and skip cleanly so the caller doesn't flag
    # the file for reconcile.
    with get_session_with_current_tenant() as db_session:
        user_file = get_user_file_by_pk(db_session, _as_uuid(user_file_id))
        deleting = user_file is None or user_file.status == UserFileStatus.DELETING
    if deleting or result is None:
        task_logger.info(
            f"_index_user_file_to_secondary - user file {user_file_id} began deleting "
            "mid-write; removing its secondary chunks"
        )
        document_index.delete(user_file_id)
        return
    if (
        result.failures
        or result.total_docs != len(documents)
        or result.total_chunks == 0
    ):
        raise RuntimeError(
            f"secondary index write incomplete for user file {user_file_id}: {result}"
        )


def _dual_write_new_file_to_secondary(
    user_file_id: str, documents: list[Document], tenant_id: str
) -> None:
    """During a reindex-port, also index a freshly-processed file into the secondary target so
    it isn't missing at swap. Target resolved fresh (catches a file crossing kickoff). Isolated:
    a failure only flags the file for the reconciler, never touching live status."""
    with get_session_with_current_tenant() as db_session:
        secondary = active_secondary_port_target(db_session)
    if secondary is None:
        return
    try:
        _index_user_file_to_secondary(user_file_id, documents, secondary, tenant_id)
    except Exception as e:
        task_logger.exception(
            f"_dual_write_new_file_to_secondary - failed id={user_file_id}; "
            f"flagging for reconcile - {e.__class__.__name__}"
        )
        with get_session_with_current_tenant() as db_session:
            mark_user_file_reconcile_pending(db_session, _as_uuid(user_file_id))


def _supply_user_file_to_secondary(user_file_id: str, tenant_id: str) -> bool:
    """The reconciler's 404 fallback: (re)supply a user file's content to the secondary target
    when a metadata update() found it missing. Returns True if the content landed (flag can
    clear), False to keep the flag — no target (INSTANT self-heals via the port) or the write
    failed (retried next scan)."""
    with get_session_with_current_tenant() as db_session:
        secondary = active_secondary_port_target(db_session)
        user_file = get_user_file_by_pk(db_session, _as_uuid(user_file_id))
        file_id = user_file.file_id if user_file is not None else None
        file_name = user_file.name if user_file is not None else None
        incognito = user_file is not None and user_file.incognito
    # Incognito files never enter any index, so the flag clears with no write.
    if incognito:
        return True
    if secondary is None or file_id is None:
        return False

    # Fully isolated: any failure keeps the flag and never propagates into the sync task.
    # The loader self-reaps on a load failure, so staged_csv_ids stays empty there.
    staged_csv_ids: list[str] = []
    try:
        documents, staged_csv_ids = _load_user_file_documents(
            user_file_id, file_id, file_name, tenant_id
        )
        _index_user_file_to_secondary(user_file_id, documents, secondary, tenant_id)
        return True
    except Exception as e:
        task_logger.exception(
            f"_supply_user_file_to_secondary - failed id={user_file_id} "
            f"- {e.__class__.__name__}"
        )
        return False
    finally:
        delete_files_best_effort(
            staged_csv_ids,
            context=f"user-file secondary supply staging cleanup uf={user_file_id}",
        )


def _sync_metadata_and_reconcile_secondary(
    document_index: DocumentIndex,
    update_request: MetadataUpdateRequest,
    user_file_id: str,
    tenant_id: str,
) -> bool:
    """Apply the metadata update to the index; if the secondary is still porting and lacks
    the doc, supply its content instead. Returns whether the secondary now matches PRESENT."""
    try:
        document_index.update([update_request])
    except SecondaryIndexDocumentMissingError:
        task_logger.debug(
            f"user_file={user_file_id} missing from a still-porting index; "
            "supplying content."
        )
        return _supply_user_file_to_secondary(user_file_id, tenant_id)
    return True


def process_user_file_impl(
    *, user_file_id: str, tenant_id: str, redis_locking: bool
) -> None:
    """Core implementation for processing a single user file.

    When redis_locking=True, holds a per-file lease and clears the
    queued-key guard (Celery path).  When redis_locking=False, skips all Redis
    operations (BackgroundTask path).
    """
    task_logger.info(f"process_user_file_impl - Starting id={user_file_id}")
    if not redis_locking:
        _process_user_file(user_file_id, tenant_id, can_retry=False)
        return

    get_redis_client(tenant_id=tenant_id).delete(_user_file_queued_key(user_file_id))
    cache = get_cache_backend(tenant_id=tenant_id)
    with cache_lease(cache, _user_file_lock_key(user_file_id)) as held:
        if not held:
            task_logger.info(
                f"process_user_file_impl - Lock held, skipping user_file_id={user_file_id}"
            )
            return
        # Under the lease, so the failure of the pickup before this one is known.
        if cache.exists(_user_file_retry_wait_key(user_file_id)):
            task_logger.info(
                f"process_user_file_impl - Waiting for a retry, skipping user_file_id={user_file_id}"
            )
            return
        _process_user_file(user_file_id, tenant_id, can_retry=True)


def _end_failed_pickup(
    user_file_id: str,
    tenant_id: str,
    pickup: int | None,
    error: Exception,
    *,
    can_retry: bool,
) -> None:
    """Leave the file to a later pickup when the error can pass and a pickup is
    left. Else mark it FAILED. `pickup` is None when the pickup is not counted yet.

    A rate limit of the embedding provider uses up no pickup, until the file is as
    old as the longest wait of one indexing request."""
    if can_retry and pickup is not None and is_provider_rate_limit(error):
        pause_embedding_provider(tenant_id)
        with get_session_with_current_tenant() as db_session:
            if return_user_file_pickup(
                db_session,
                _as_uuid(user_file_id),
                pickup,
                max_age=datetime.timedelta(
                    seconds=EMBEDDING_RATE_LIMIT_MAX_WAIT_SECONDS
                ),
            ):
                task_logger.warning(
                    f"process_user_file_impl - Rate-limited, retry later id={user_file_id}"
                )
                return
    retry = (
        can_retry
        and pickup is not None
        and pickup < USER_FILE_PROCESSING_MAX_ATTEMPTS
        and is_transient_error(error)
    )
    with get_session_with_current_tenant() as db_session:
        ended = end_user_file_pickup(
            db_session,
            _as_uuid(user_file_id),
            pickup,
            UserFileStatus.PROCESSING if retry else UserFileStatus.FAILED,
        )
    if not ended or not retry or pickup is None:
        return
    delay = _RETRY_DELAYS_S[min(pickup, len(_RETRY_DELAYS_S)) - 1]
    task_logger.warning(
        f"process_user_file_impl - Retry in {delay}s after pickup {pickup} id={user_file_id}"
    )
    try:
        get_cache_backend(tenant_id=tenant_id).set(
            _user_file_retry_wait_key(user_file_id), 1, ex=delay
        )
    except CACHE_TRANSIENT_ERRORS:
        # The beat needs Redis too, so it sends the file when Redis is back.
        task_logger.warning(
            f"process_user_file_impl - Could not delay the retry id={user_file_id}"
        )


def _process_user_file(user_file_id: str, tenant_id: str, *, can_retry: bool) -> None:
    start = time.monotonic()
    documents: list[Document] = []
    pickup: int | None = None
    try:
        # Short session: count the pickup and read what we need, then release
        # the connection before the slow file-I/O and indexing pipeline phases.
        with get_session_with_current_tenant() as db_session:
            uf = get_user_file_by_pk(db_session, _as_uuid(user_file_id))
            if not uf:
                task_logger.warning(
                    f"process_user_file_impl - UserFile not found id={user_file_id}"
                )
                return

            if uf.status not in (
                UserFileStatus.PROCESSING,
                UserFileStatus.INDEXING,
            ):
                task_logger.info(
                    f"process_user_file_impl - Skipping id={user_file_id} status={uf.status}"
                )
                return

            uses_embeddings = not DISABLE_VECTOR_DB and not uf.incognito
            if (
                can_retry
                and uses_embeddings
                and embedding_provider_is_paused(tenant_id)
            ):
                task_logger.info(
                    f"process_user_file_impl - Provider pause, skipping id={user_file_id}"
                )
                return

            pickup = consume_user_file_processing_attempt(db_session, uf)
            if pickup is None:
                task_logger.error(
                    f"process_user_file_impl - No pickup for id={user_file_id}"
                )
                return

            file_id = uf.file_id
            file_name = uf.name
        # DB connection returned to pool here; file I/O and indexing run without it.

        try:
            if can_retry and uses_embeddings:
                check_refused_embedding_provider(tenant_id)
            documents, staged_csv_ids = _load_user_file_documents(
                user_file_id, file_id, file_name, tenant_id
            )
            try:
                # Incognito uploads get text extraction for chat use but never
                # enter the search index.
                if not uses_embeddings:
                    _process_user_file_without_vector_db(
                        user_file_id=user_file_id,
                        documents=documents,
                        pickup=pickup,
                    )
                else:
                    _process_user_file_with_indexing(
                        user_file_id=user_file_id,
                        documents=documents,
                        tenant_id=tenant_id,
                        pickup=pickup,
                    )
            finally:
                delete_files_best_effort(
                    staged_csv_ids,
                    context=f"user-file tabular staging cleanup uf={user_file_id}",
                )
        except UserFilePickupSupersededSkip:
            task_logger.warning(
                f"process_user_file_impl - A later pickup has the file, id={user_file_id}"
            )
            return
        except CacheLockLostError:
            # This worker was frozen, or the cache was down, during the index write.
            # Another pickup can own the file now, so its status stays. This write may
            # have put older project and access metadata over newer.
            task_logger.warning(
                f"process_user_file_impl - Lost the write lock, id={user_file_id}"
            )
            with get_session_with_current_tenant() as db_session:
                mark_user_file_needs_project_sync(db_session, _as_uuid(user_file_id))
            return
        except Exception as e:
            task_logger.exception(
                f"process_user_file_impl - Error processing file id={user_file_id} - {e.__class__.__name__}"
            )
            _end_failed_pickup(user_file_id, tenant_id, pickup, e, can_retry=can_retry)
            return

        elapsed = time.monotonic() - start
        task_logger.info(
            f"process_user_file_impl - Finished id={user_file_id} docs={len(documents)} elapsed={elapsed:.2f}s"
        )
    except Exception as e:
        _end_failed_pickup(user_file_id, tenant_id, pickup, e, can_retry=can_retry)
        task_logger.exception(
            f"process_user_file_impl - Error processing file id={user_file_id} - {e.__class__.__name__}"
        )
        raise


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.PROCESS_SINGLE_USER_FILE,
    bind=True,
    ignore_result=True,
)
def process_single_user_file(
    self: Task,  # noqa: ARG001
    *,
    user_file_id: str,
    tenant_id: str,
) -> None:
    process_user_file_impl(
        user_file_id=user_file_id, tenant_id=tenant_id, redis_locking=True
    )


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CHECK_FOR_USER_FILE_DELETE,
    soft_time_limit=300,
    bind=True,
    ignore_result=True,
)
def check_for_user_file_delete(self: Task, *, tenant_id: str) -> None:
    """Scan for user files with DELETING status and enqueue per-file tasks.

    Three mechanisms prevent queue runaway (mirrors check_user_file_processing):

    1. **Queue depth backpressure** – if the broker queue already has more than
       USER_FILE_DELETE_MAX_QUEUE_DEPTH items we skip this beat cycle entirely.

    2. **Per-file queued guard** – before enqueuing a task we set a short-lived
       Redis key (TTL = CELERY_USER_FILE_DELETE_TASK_EXPIRES).  If that key
       already exists the file already has a live task in the queue, so we skip
       it.  The worker deletes the key the moment it picks up the task so the
       next beat cycle can re-enqueue if the file is still DELETING.

    3. **Task expiry** – every enqueued task carries an `expires` value equal to
       CELERY_USER_FILE_DELETE_TASK_EXPIRES.  If a task is still sitting in
       the queue after that deadline, Celery discards it without touching the DB.
    """
    task_logger.info("check_for_user_file_delete - Starting")
    redis_client = get_redis_client(tenant_id=tenant_id)
    lock: RedisLock = redis_client.lock(
        OnyxRedisLocks.USER_FILE_DELETE_BEAT_LOCK,
        timeout=CELERY_GENERIC_BEAT_LOCK_TIMEOUT,
    )
    if not lock.acquire(blocking=False):
        return None

    enqueued = 0
    skipped_guard = 0
    try:
        # --- Protection 1: queue depth backpressure ---
        # NOTE: must use the broker's Redis client (not redis_client) because
        # Celery queues live on a separate Redis DB with CELERY_SEPARATOR keys.
        r_celery = celery_get_broker_client(self.app)
        queue_len = celery_get_queue_length(OnyxCeleryQueues.USER_FILE_DELETE, r_celery)
        if queue_len > USER_FILE_DELETE_MAX_QUEUE_DEPTH:
            task_logger.warning(
                f"check_for_user_file_delete - Queue depth {queue_len} exceeds "
                f"{USER_FILE_DELETE_MAX_QUEUE_DEPTH}, skipping enqueue for "
                f"tenant={tenant_id}"
            )
            return None

        with get_session_with_current_tenant() as db_session:
            # Orphaned incognito uploads (teardown never arrived) join the
            # DELETING pool here so the standard machinery below cleans them.
            stale_incognito = sweep_stale_incognito_user_files(db_session)
            # Always: the sweep also restarts the orphan clock on sessions it
            # found live, which is lost if only a queued file triggers this.
            db_session.commit()
            if stale_incognito:
                task_logger.info(
                    f"check_for_user_file_delete - Queued {len(stale_incognito)} "
                    f"stale incognito files for tenant={tenant_id}"
                )
            user_file_ids = fetch_user_file_ids_by_status(
                db_session, UserFileStatus.DELETING
            )

        for user_file_id in user_file_ids:
            queued_key = _user_file_delete_queued_key(user_file_id)
            guard_set = redis_client.set(
                queued_key,
                1,
                ex=CELERY_USER_FILE_DELETE_TASK_EXPIRES,
                nx=True,
            )
            if not guard_set:
                skipped_guard += 1
                continue

            try:
                send_user_file_delete_task(self.app, user_file_id, tenant_id)
            except Exception:
                redis_client.delete(queued_key)
                raise
            enqueued += 1
    finally:
        if lock.owned():
            lock.release()

    task_logger.info(
        f"check_for_user_file_delete - Enqueued {enqueued} tasks, skipped_guard={skipped_guard} for tenant={tenant_id}"
    )
    return None


def delete_user_file_impl(
    *, user_file_id: str, tenant_id: str, redis_locking: bool
) -> None:
    """Core implementation for deleting a single user file.

    When redis_locking=True, acquires a per-file Redis lock (Celery path).
    When redis_locking=False, skips Redis operations (BackgroundTask path).
    """
    task_logger.info(f"delete_user_file_impl - Starting id={user_file_id}")

    file_lock: RedisLock | None = None
    if redis_locking:
        redis_client = get_redis_client(tenant_id=tenant_id)
        # Clear the queued guard so the beat can re-enqueue if deletion fails
        # and the file remains in DELETING status.
        redis_client.delete(_user_file_delete_queued_key(user_file_id))
        file_lock = redis_client.lock(
            _user_file_delete_lock_key(user_file_id),
            timeout=CELERY_GENERIC_BEAT_LOCK_TIMEOUT,
        )
        if file_lock is not None and not file_lock.acquire(blocking=False):
            task_logger.info(
                f"delete_user_file_impl - Lock held, skipping user_file_id={user_file_id}"
            )
            return

    try:
        # An indexing write of the file holds this lock, so its chunks land
        # before the delete below removes them.
        with document_write_lock(
            tenant_id, [user_file_id], wait_s=_USER_FILE_WRITE_LOCK_WAIT_S
        ) as confirm_held:
            document_index: DocumentIndex | None = None
            chunk_count_from_db: int | None = None
            file_id: str = ""
            preview_file_id: str | None = None

            with get_session_with_current_tenant() as db_session:
                user_file = get_user_file_by_pk(db_session, _as_uuid(user_file_id))
                if not user_file:
                    task_logger.info(
                        f"delete_user_file_impl - User file not found id={user_file_id}"
                    )
                    return

                file_id = user_file.file_id
                preview_file_id = user_file.preview_file_id
                chunk_count_from_db = user_file.chunk_count

                if not DISABLE_VECTOR_DB:
                    active_search_settings = get_active_search_settings(db_session)
                    document_index = get_default_document_index(
                        search_settings=active_search_settings.primary,
                        secondary_search_settings=active_search_settings.secondary,
                    )

                    # Record the deletion before the index delete (below) so a racing port's
                    # sweep removes any chunk its create-only copy resurrects. No-op when no
                    # port targets this file.
                    if user_file.user_id is not None:
                        recorded = record_port_orphan_candidates_for_user_file(
                            db_session,
                            port_user_id=user_file.user_id,
                            document_id=str(user_file.id),
                            primary=active_search_settings.primary,
                            secondary=active_search_settings.secondary,
                        )
                        if recorded:
                            db_session.commit()

            # Phase 2: vector DB deletes + file store deletes (no DB session held).
            # Pass the DB chunk count when known; otherwise None, which the document
            # index resolves itself.
            if document_index is not None:
                chunk_count: int | None = (
                    chunk_count_from_db
                    if chunk_count_from_db is not None and chunk_count_from_db > 0
                    else None
                )
                document_index.delete(
                    user_file_id,
                    chunk_count=chunk_count,
                )

            file_store = get_default_file_store()
            blob_deleted = True
            try:
                if preview_file_id is not None:
                    file_store.delete_file(preview_file_id, error_on_missing=False)
                file_store.delete_file(file_id, error_on_missing=False)
                file_store.delete_file(
                    user_file_id_to_plaintext_file_name(_as_uuid(user_file_id)),
                    error_on_missing=False,
                )
            except Exception as e:
                blob_deleted = False
                task_logger.exception(
                    f"delete_user_file_impl - Error deleting file id={user_file_id} - {e.__class__.__name__}"
                )

            # Phase 3: short write session, removing the DB record. The row is the
            # only handle a retry has on the blob, so a refused delete keeps it.
            if not blob_deleted:
                task_logger.warning(
                    f"delete_user_file_impl - Keeping row id={user_file_id} for retry"
                )
                return
            with get_session_with_current_tenant() as db_session:
                user_file = get_user_file_by_pk(db_session, _as_uuid(user_file_id))
                if user_file is not None:
                    delete_user_file__no_commit(db_session, user_file)
                    confirm_held()
                    db_session.commit()
            task_logger.info(f"delete_user_file_impl - Completed id={user_file_id}")
    except CacheLockAcquisitionError:
        # The file stays DELETING, so the beat sends the delete again.
        task_logger.info(
            f"delete_user_file_impl - File is being indexed; retrying later id={user_file_id}"
        )
    except Exception as e:
        task_logger.exception(
            f"delete_user_file_impl - Error processing file id={user_file_id} - {e.__class__.__name__}"
        )
        raise
    finally:
        if file_lock is not None and file_lock.owned():
            file_lock.release()


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.DELETE_SINGLE_USER_FILE,
    bind=True,
    ignore_result=True,
)
def process_single_user_file_delete(
    self: Task,  # noqa: ARG001
    *,
    user_file_id: str,
    tenant_id: str,
) -> None:
    delete_user_file_impl(
        user_file_id=user_file_id, tenant_id=tenant_id, redis_locking=True
    )


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CHECK_FOR_USER_FILE_PROJECT_SYNC,
    soft_time_limit=300,
    bind=True,
    ignore_result=True,
)
def check_for_user_file_project_sync(self: Task, *, tenant_id: str) -> None:
    """Scan for user files needing project sync and enqueue per-file tasks."""
    task_logger.info("Starting")

    redis_client = get_redis_client(tenant_id=tenant_id)
    lock: RedisLock = redis_client.lock(
        OnyxRedisLocks.USER_FILE_PROJECT_SYNC_BEAT_LOCK,
        timeout=CELERY_GENERIC_BEAT_LOCK_TIMEOUT,
    )

    if not lock.acquire(blocking=False):
        return None

    enqueued = 0
    skipped_guard = 0
    try:
        queue_depth = get_user_file_project_sync_queue_depth(self.app)
        if queue_depth > USER_FILE_PROJECT_SYNC_MAX_QUEUE_DEPTH:
            task_logger.warning(
                f"Queue depth {queue_depth} exceeds "
                f"{USER_FILE_PROJECT_SYNC_MAX_QUEUE_DEPTH}, skipping enqueue for tenant={tenant_id}"
            )
            return None

        with get_session_with_current_tenant() as db_session:
            user_file_ids = fetch_user_file_ids_needing_sync(db_session)

        for user_file_id in user_file_ids:
            if not enqueue_user_file_project_sync_task(
                celery_app=self.app,
                redis_client=redis_client,
                user_file_id=user_file_id,
                tenant_id=tenant_id,
                priority=OnyxCeleryPriority.HIGH,
            ):
                skipped_guard += 1
                continue
            enqueued += 1
    finally:
        if lock.owned():
            lock.release()

    task_logger.info(
        f"Enqueued {enqueued} Skipped guard {skipped_guard} tasks for tenant={tenant_id}"
    )
    return None


def _user_file_index_metadata(
    user_file: UserFile,
) -> tuple[set[int], set[int], DocumentAccess | None]:
    """The project ids, persona ids and access that a user file's chunks carry.
    Needs the relationships that fetch_user_files_with_access_relationships loads."""
    return (
        {project.id for project in user_file.projects},
        {persona.id for persona in user_file.assistants if not persona.deleted},
        build_access_for_user_files([user_file]).get(str(user_file.id)),
    )


def project_sync_user_file_impl(
    *, user_file_id: str, tenant_id: str, redis_locking: bool
) -> None:
    """Core implementation for syncing a user file's project/persona metadata.

    When redis_locking=True, acquires a per-file Redis lock and clears the
    queued-key guard (Celery path).  When redis_locking=False, skips Redis
    operations (BackgroundTask path).
    """
    task_logger.info(f"project_sync_user_file_impl - Starting id={user_file_id}")

    file_lock: RedisLock | None = None
    if redis_locking:
        redis_client = get_redis_client(tenant_id=tenant_id)
        redis_client.delete(_user_file_project_sync_queued_key(user_file_id))
        file_lock = redis_client.lock(
            user_file_project_sync_lock_key(user_file_id),
            timeout=CELERY_USER_FILE_PROJECT_SYNC_LOCK_TIMEOUT,
        )
        if file_lock is not None and not file_lock.acquire(blocking=False):
            task_logger.info(
                f"project_sync_user_file_impl - Lock held, skipping user_file_id={user_file_id}"
            )
            return

    try:
        # An indexing write of the file holds this lock, so the sync never
        # reads metadata before a write and lands its update under it.
        with document_write_lock(
            tenant_id, [user_file_id], wait_s=_USER_FILE_WRITE_LOCK_WAIT_S
        ) as confirm_held:
            # Phase 1: short read session — extract all data needed for the document
            # index, then release the connection before the network-bound update calls.
            document_index: DocumentIndex | None = None
            synced_metadata: tuple[set[int], set[int], DocumentAccess | None] | None = (
                None
            )
            file_id_str: str = ""
            chunk_count: int | None = None

            with get_session_with_current_tenant() as db_session:
                user_files = fetch_user_files_with_access_relationships(
                    [user_file_id],
                    db_session,
                    eager_load_groups=global_version.is_ee_version(),
                )
                user_file = user_files[0] if user_files else None
                if not user_file:
                    task_logger.info(
                        f"project_sync_user_file_impl - User file not found id={user_file_id}"
                    )
                    return

                if not DISABLE_VECTOR_DB:
                    active_search_settings = get_active_search_settings(db_session)
                    # INSTANT-promoted primary still backfilling: defer updates to
                    # not-yet-ported files, else the create-only port reinstalls a stale ACL.
                    primary_backfill_in_progress = (
                        active_search_settings.primary.port_backfill_source_id
                        is not None
                        and port_backfill_has_pending_work(
                            db_session, active_search_settings.primary.id
                        )
                    )
                    document_index = get_default_document_index(
                        search_settings=active_search_settings.primary,
                        secondary_search_settings=active_search_settings.secondary,
                        primary_backfill_in_progress=primary_backfill_in_progress,
                    )

                    file_id_str = str(user_file.id)
                    chunk_count = user_file.chunk_count
                    synced_metadata = _user_file_index_metadata(user_file)
            # DB connection returned to pool here; index update calls run without it.

            secondary_consistent = True
            if document_index is not None and synced_metadata is not None:
                project_ids, persona_ids, access = synced_metadata
                update_request = MetadataUpdateRequest(
                    document_ids=[file_id_str],
                    doc_id_to_chunk_cnt={
                        file_id_str: chunk_count if chunk_count is not None else -1
                    },
                    access=access,
                    project_ids=project_ids,
                    persona_ids=persona_ids,
                )
                secondary_consistent = _sync_metadata_and_reconcile_secondary(
                    document_index, update_request, user_file_id, tenant_id
                )

            task_logger.info(
                f"project_sync_user_file_impl - User file id={user_file_id}"
            )

            # Phase 3: short write session — mark sync as done. Lock the row before
            # the re-read: a project or persona change also updates this row, so it
            # either committed before the re-read or raises the flags after this commit.
            with get_session_with_current_tenant() as db_session:
                lock_user_file_statuses(
                    db_session, [_as_uuid(user_file_id)], nowait=False
                )
                user_files = fetch_user_files_with_access_relationships(
                    [user_file_id],
                    db_session,
                    eager_load_groups=global_version.is_ee_version(),
                )
                user_file = user_files[0] if user_files else None
                if user_file is not None:
                    # A change that committed after phase 1 is not in the index yet,
                    # so its flags stay up for the next sync.
                    if (
                        synced_metadata is None
                        or _user_file_index_metadata(user_file) == synced_metadata
                    ):
                        user_file.needs_project_sync = False
                        user_file.needs_persona_sync = False
                    user_file.last_project_sync_at = datetime.datetime.now(
                        datetime.timezone.utc
                    )
                    # Flag only a portable (COMPLETED) file — a non-portable one is never ported,
                    # so its flag would never reconcile (leave it clear instead).
                    user_file.secondary_reconcile_pending = (
                        not secondary_consistent
                        and user_file.status == UserFileStatus.COMPLETED
                    )
                    add_user_file__no_commit(db_session, user_file)
                    confirm_held()
                    db_session.commit()

    except CacheLockAcquisitionError:
        # The flags stay up, so the beat sends the sync again.
        task_logger.info(
            f"project_sync_user_file_impl - File is being indexed; retrying later id={user_file_id}"
        )
    except Exception as e:
        task_logger.exception(
            f"project_sync_user_file_impl - Error syncing project for file id={user_file_id} - {e.__class__.__name__}"
        )
        raise
    finally:
        if file_lock is not None and file_lock.owned():
            file_lock.release()


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.PROCESS_SINGLE_USER_FILE_PROJECT_SYNC,
    bind=True,
    ignore_result=True,
)
def process_single_user_file_project_sync(
    self: Task,  # noqa: ARG001
    *,
    user_file_id: str,
    tenant_id: str,
) -> None:
    project_sync_user_file_impl(
        user_file_id=user_file_id, tenant_id=tenant_id, redis_locking=True
    )


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CHECK_FOR_INCOGNITO_FILE_CLEANUP,
    soft_time_limit=300,
    bind=True,
    ignore_result=True,
)
def check_for_incognito_file_cleanup(self: Task, *, tenant_id: str) -> None:  # noqa: ARG001
    """Retry pending context teardown and deletion of tool-generated blobs.

    A blob's own record carries the session that produced it, and deleting the
    blob deletes the record, so anything still stamped is what a store failure
    left behind."""
    redis_client = get_redis_client(tenant_id=tenant_id)
    lock: RedisLock = redis_client.lock(
        OnyxRedisLocks.INCOGNITO_FILE_CLEANUP_BEAT_LOCK,
        timeout=CELERY_GENERIC_BEAT_LOCK_TIMEOUT,
    )
    if not lock.acquire(blocking=False):
        return
    try:
        retry_incognito_teardowns()
        with get_session_with_current_tenant() as db_session:
            sweep_incognito_generated_files(db_session)
    finally:
        if lock.owned():
            lock.release()
