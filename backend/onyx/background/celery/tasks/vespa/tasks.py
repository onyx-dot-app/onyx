import contextlib
import random
import time
from collections.abc import Callable, Generator
from datetime import datetime, timezone
from typing import Any, cast

from celery import Celery, Task, shared_task
from celery.exceptions import SoftTimeLimitExceeded
from redis.lock import Lock as RedisLock
from sqlalchemy.orm import Session

from onyx.background.celery.apps.app_base import task_logger
from onyx.background.celery.celery_redis import celery_get_broker_client
from onyx.background.celery.tasks.shared.tasks import build_metadata_update_requests
from onyx.background.celery.tasks.vespa.document_sync import (
    DOCUMENT_SYNC_FENCE_KEY,
    get_document_sync_payload,
    get_document_sync_remaining,
    get_metadata_sync_taskset_key,
    is_dropped_metadata_sync_task,
    reset_document_sync,
    reset_stalled_metadata_sync,
    try_generate_stale_document_sync_tasks,
)
from onyx.configs.app_configs import DOCUMENT_INDEX_SYNC_MAX_TASKS, JOB_TIMEOUT
from onyx.configs.constants import (
    CELERY_DOCUMENT_SYNC_BEAT_LOCK_TIMEOUT,
    DOCUMENT_METADATA_SYNC_BATCH_SIZE,
    OnyxCeleryTask,
    OnyxRedisConstants,
    OnyxRedisLocks,
)
from onyx.db.document import (
    filter_document_ids_with_indexable_cc_pair,
    get_documents_by_ids,
    get_metadata_entry_counts,
    mark_document_ids_for_sync,
    mark_documents_as_synced,
)
from onyx.db.document_set import (
    delete_document_set,
    fetch_document_set_template_ids,
    fetch_document_sets,
    get_document_set_by_id,
    mark_document_set_as_synced,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import SyncStatus, SyncType
from onyx.db.models import DocumentSet, UserGroup
from onyx.db.port_attempt import port_backfill_has_pending_work
from onyx.db.search_settings import get_active_search_settings
from onyx.db.sync_record import (
    cleanup_sync_records,
    insert_sync_record,
    update_sync_record_status,
)
from onyx.document_index.factory import get_default_document_index
from onyx.document_index.interfaces import (
    DocumentIndex,
    MetadataUpdateRequest,
    SecondaryIndexDocumentMissingError,
)
from onyx.redis.redis_document_set import RedisDocumentSet
from onyx.redis.redis_metadata_sync import (
    forget_metadata_sync_task,
    iterate_killed_metadata_sync_tasks,
    metadata_sync_task_running,
)
from onyx.redis.redis_pool import (
    get_redis_client,
    get_redis_replica_client,
    redis_lock_dump,
)
from onyx.redis.redis_usergroup import RedisUserGroup
from onyx.redis.tenant_redis_client import TenantRedisClient
from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import (
    fetch_versioned_implementation,
    fetch_versioned_implementation_with_fallback,
    global_version,
    noop_fallback,
)

logger = setup_logger()

METADATA_SYNC_MAX_RETRIES = 3
METADATA_SYNC_MAX_FAILURES_IN_ROW = 3

# Every light worker thread can hold this much at one time.
METADATA_SYNC_MAX_BYTES = 32 * 1024 * 1024
# Estimated peak for each chunk update or ACL entry of a document.
_METADATA_ENTRY_BYTES = 600


@contextlib.contextmanager
def _log_error_and_continue(action: str) -> Generator[None, None, None]:
    """One part of the check must not stop the others. The next check tries it
    again."""
    try:
        yield
    except SoftTimeLimitExceeded:
        raise
    except Exception:
        task_logger.exception(f"check_for_vespa_sync_task could not {action}")


def _mark_documents_of_killed_tasks(r: TenantRedisClient, lock: RedisLock) -> None:
    for task_id, document_ids in iterate_killed_metadata_sync_tasks(r):
        # A locked row takes up to 2 seconds for each task.
        lock.reacquire()
        with _log_error_and_continue(f"mark the documents of task {task_id}"):
            with get_session_with_current_tenant() as db_session:
                mark_document_ids_for_sync(db_session, document_ids)
            forget_metadata_sync_task(r, task_id)
            task_logger.warning(
                f"Marked the documents of a killed metadata sync task: "
                f"task_id={task_id} docs={len(document_ids)}"
            )


# celery auto associates tasks created inside another task,
# which bloats the result metadata considerably. trail=False prevents this.
# TODO(andrei): Rename all these kinds of functions from *vespa* to a more
# generic *document_index*.
@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CHECK_FOR_VESPA_SYNC_TASK,
    ignore_result=True,
    soft_time_limit=JOB_TIMEOUT,
    trail=False,
    bind=True,
)
def check_for_vespa_sync_task(self: Task, *, tenant_id: str) -> bool | None:
    """Runs periodically to check if any document needs syncing.
    Generates sets of tasks for Celery if syncing is needed."""

    # Useful for debugging timing issues with reacquisitions.
    # TODO: remove once more generalized logging is in place
    task_logger.info("check_for_vespa_sync_task started")

    time_start = time.monotonic()

    r = get_redis_client()
    r_replica = get_redis_replica_client()

    lock_beat: RedisLock = r.lock(
        OnyxRedisLocks.CHECK_VESPA_SYNC_BEAT_LOCK,
        timeout=CELERY_DOCUMENT_SYNC_BEAT_LOCK_TIMEOUT,
    )

    # these tasks should never overlap
    if not lock_beat.acquire(blocking=False):
        return None

    try:
        _mark_documents_of_killed_tasks(r, lock_beat)

        # 1/3: KICKOFF
        with get_session_with_current_tenant() as db_session:
            try_generate_stale_document_sync_tasks(
                self.app,
                DOCUMENT_INDEX_SYNC_MAX_TASKS,
                db_session,
                r,
                lock_beat,
                tenant_id,
            )

        # region document set scan
        lock_beat.reacquire()
        document_set_ids: list[int] = []
        with get_session_with_current_tenant() as db_session:
            # check if any document sets are not synced
            document_set_info = fetch_document_sets(
                user_id=None, db_session=db_session, include_outdated=True
            )

            for document_set, _ in document_set_info:
                document_set_ids.append(document_set.id)

        for document_set_id in document_set_ids:
            lock_beat.reacquire()
            with (
                _log_error_and_continue(f"sync document set {document_set_id}"),
                get_session_with_current_tenant() as db_session,
            ):
                try_generate_document_set_sync_tasks(
                    self.app, document_set_id, db_session, r, lock_beat, tenant_id
                )
        # endregion

        # check if any user groups are not synced
        lock_beat.reacquire()
        if global_version.is_ee_version():
            try:
                fetch_user_groups = fetch_versioned_implementation(
                    "onyx.db.user_group", "fetch_user_groups"
                )
            except ModuleNotFoundError:
                # Always exceptions on the MIT version, which is expected
                # We shouldn't actually get here if the ee version check works
                pass
            else:
                usergroup_ids: list[int] = []
                with get_session_with_current_tenant() as db_session:
                    user_groups = fetch_user_groups(
                        db_session=db_session, only_up_to_date=False
                    )

                    usergroup_ids.extend(usergroup.id for usergroup in user_groups)

                for usergroup_id in usergroup_ids:
                    lock_beat.reacquire()
                    with (
                        _log_error_and_continue(f"sync user group {usergroup_id}"),
                        get_session_with_current_tenant() as db_session,
                    ):
                        try_generate_user_group_sync_tasks(
                            self.app, usergroup_id, db_session, r, lock_beat, tenant_id
                        )

        # 2/3: VALIDATE: TODO

        # 3/3: FINALIZE
        lock_beat.reacquire()
        keys = cast(set[Any], r_replica.smembers(OnyxRedisConstants.ACTIVE_FENCES))
        for key in keys:
            key_bytes = cast(bytes, key)

            if not r.exists(key_bytes):
                r.srem(OnyxRedisConstants.ACTIVE_FENCES, key_bytes)
                continue

            key_str = key_bytes.decode("utf-8")
            # NOTE: removing the "Redis*" classes, prefer to just have functions to
            # do these things going forward. In short, things should generally be like the doc
            # sync task rather than the others
            taskset_key = get_metadata_sync_taskset_key(key_str)
            if taskset_key is not None and reset_stalled_metadata_sync(
                r,
                celery_get_broker_client(self.app),
                fence_key=key_str,
                taskset_key=taskset_key,
                lock=lock_beat,
            ):
                continue

            if key_str == DOCUMENT_SYNC_FENCE_KEY:
                monitor_document_sync_taskset(r)
            elif key_str.startswith(RedisDocumentSet.FENCE_PREFIX):
                with get_session_with_current_tenant() as db_session:
                    monitor_document_set_taskset(tenant_id, key_bytes, r, db_session)
            elif key_str.startswith(RedisUserGroup.FENCE_PREFIX):
                monitor_usergroup_taskset = (
                    fetch_versioned_implementation_with_fallback(
                        "onyx.background.celery.tasks.vespa.tasks",
                        "monitor_usergroup_taskset",
                        noop_fallback,
                    )
                )
                with get_session_with_current_tenant() as db_session:
                    monitor_usergroup_taskset(tenant_id, key_bytes, r, db_session)

    except SoftTimeLimitExceeded:
        task_logger.info(
            "Soft time limit exceeded, task is being terminated gracefully."
        )
    except Exception:
        task_logger.exception("Unexpected exception during vespa metadata sync")
    finally:
        if lock_beat.owned():
            lock_beat.release()
        else:
            task_logger.error(
                f"check_for_vespa_sync_task - Lock not owned on completion: tenant={tenant_id}"
            )
            redis_lock_dump(lock_beat, r)

    time_elapsed = time.monotonic() - time_start
    task_logger.debug(f"check_for_vespa_sync_task finished: elapsed={time_elapsed:.2f}")
    return True


def try_generate_document_set_sync_tasks(
    celery_app: Celery,
    document_set_id: int,
    db_session: Session,
    r: TenantRedisClient,
    lock_beat: RedisLock,
    tenant_id: str,
) -> int | None:
    lock_beat.reacquire()

    rds = RedisDocumentSet(tenant_id, document_set_id)

    # don't generate document set sync tasks if tasks are still pending
    if rds.fenced:
        return None

    # don't generate sync tasks if we're up to date
    # race condition with the monitor/cleanup function if we use a cached result!
    document_set = get_document_set_by_id(
        db_session=db_session,
        document_set_id=document_set_id,
    )
    if not document_set:
        return None

    if document_set.is_up_to_date:
        # there should be no in-progress sync records if this is up to date
        # clean it up just in case things got into a bad state
        cleanup_sync_records(
            db_session=db_session,
            entity_id=document_set_id,
            sync_type=SyncType.DOCUMENT_SET,
        )
        return None

    # add tasks to celery and build up the task set to monitor in redis
    r.delete(rds.taskset_key)

    task_logger.info(
        f"RedisDocumentSet.generate_tasks starting. document_set_id={document_set.id}"
    )

    # Add all documents that need to be updated into the queue
    num_docs = rds.generate_tasks(
        DOCUMENT_INDEX_SYNC_MAX_TASKS, celery_app, db_session, r, lock_beat, tenant_id
    )
    if num_docs is None:
        return None

    # Currently we are allowing the sync to proceed with 0 tasks.
    # It's possible for sets/groups to be generated initially with no entries
    # and they still need to be marked as up to date.

    task_logger.info(
        f"RedisDocumentSet.generate_tasks finished. document_set={document_set.id} docs_queued={num_docs}"
    )

    # create before setting fence to avoid race condition where the monitoring
    # task updates the sync record before it is created
    try:
        insert_sync_record(
            db_session=db_session,
            entity_id=document_set_id,
            sync_type=SyncType.DOCUMENT_SET,
        )
    except Exception:
        task_logger.exception("insert_sync_record exceptioned.")

    # set this only after all tasks have been added
    rds.set_fence(num_docs)
    return num_docs


def try_generate_user_group_sync_tasks(
    celery_app: Celery,
    usergroup_id: int,
    db_session: Session,
    r: TenantRedisClient,
    lock_beat: RedisLock,
    tenant_id: str,
) -> int | None:
    lock_beat.reacquire()

    rug = RedisUserGroup(tenant_id, usergroup_id)
    if rug.fenced:
        # don't generate sync tasks if tasks are still pending
        return None

    # race condition with the monitor/cleanup function if we use a cached result!
    fetch_user_group = cast(
        Callable[[Session, int], UserGroup | None],
        fetch_versioned_implementation("onyx.db.user_group", "fetch_user_group"),
    )

    usergroup = fetch_user_group(db_session, usergroup_id)
    if not usergroup:
        return None

    if usergroup.is_up_to_date:
        # there should be no in-progress sync records if this is up to date
        # clean it up just in case things got into a bad state
        cleanup_sync_records(
            db_session=db_session,
            entity_id=usergroup_id,
            sync_type=SyncType.USER_GROUP,
        )
        return None

    # add tasks to celery and build up the task set to monitor in redis
    r.delete(rug.taskset_key)

    # Add all documents that need to be updated into the queue
    task_logger.info(
        f"RedisUserGroup.generate_tasks starting. usergroup_id={usergroup.id}"
    )
    num_docs = rug.generate_tasks(
        DOCUMENT_INDEX_SYNC_MAX_TASKS, celery_app, db_session, r, lock_beat, tenant_id
    )
    if num_docs is None:
        return None

    # Currently we are allowing the sync to proceed with 0 tasks.
    # It's possible for sets/groups to be generated initially with no entries
    # and they still need to be marked as up to date.

    task_logger.info(
        f"RedisUserGroup.generate_tasks finished. usergroup={usergroup.id} docs_queued={num_docs}"
    )

    # create before setting fence to avoid race condition where the monitoring
    # task updates the sync record before it is created
    try:
        insert_sync_record(
            db_session=db_session,
            entity_id=usergroup_id,
            sync_type=SyncType.USER_GROUP,
        )
    except Exception:
        task_logger.exception("insert_sync_record exceptioned.")

    # set this only after all tasks have been added
    rug.set_fence(num_docs)

    return num_docs


def monitor_document_sync_taskset(r: TenantRedisClient) -> None:
    initial_count = get_document_sync_payload(r)
    if initial_count is None:
        return

    remaining = get_document_sync_remaining(r)
    task_logger.info(
        f"Document sync progress: remaining_tasks={remaining} docs={initial_count}"
    )
    if remaining == 0:
        reset_document_sync(r)
        task_logger.info(f"Successfully synced all documents. count={initial_count}")


def monitor_document_set_taskset(
    tenant_id: str, key_bytes: bytes, r: TenantRedisClient, db_session: Session
) -> None:
    fence_key = key_bytes.decode("utf-8")
    document_set_id_str = RedisDocumentSet.get_id_from_fence_key(fence_key)
    if document_set_id_str is None:
        task_logger.warning(f"could not parse document set id from {fence_key}")
        return

    document_set_id = int(document_set_id_str)

    rds = RedisDocumentSet(tenant_id, document_set_id)
    if not rds.fenced:
        return

    initial_count = rds.payload
    if initial_count is None:
        return

    count = r.scard(rds.taskset_key)
    task_logger.info(
        f"Document set sync progress: document_set={document_set_id} remaining_tasks={count} docs={initial_count}"
    )
    if count > 0:
        update_sync_record_status(
            db_session=db_session,
            entity_id=document_set_id,
            sync_type=SyncType.DOCUMENT_SET,
            sync_status=SyncStatus.IN_PROGRESS,
            # A task in the taskset can hold a full batch.
            num_docs_synced=max(
                0, initial_count - count * DOCUMENT_METADATA_SYNC_BATCH_SIZE
            ),
        )
        return

    # The row lock: a template delete marks the set under the same lock, so
    # it cannot commit between the membership reads and the synced write.
    document_set = cast(
        DocumentSet,
        get_document_set_by_id(
            db_session=db_session,
            document_set_id=document_set_id,
            prefetch_relationships=True,
            for_update=True,
        ),
    )  # casting since we "know" a document set with this ID exists
    if document_set:
        has_connector_pairs = bool(document_set.connector_credential_pairs)
        # Federated connectors should keep a document set alive even without cc pairs.
        has_federated_connectors = bool(
            getattr(document_set, "federated_connectors", [])  # ods: ignore[getattr]
        )

        # A personal index template keeps the set alive before any user
        # connects (no user pairs yet).
        has_templates = bool(
            fetch_document_set_template_ids(db_session, document_set_id)
        )

        if (
            not has_connector_pairs
            and not has_federated_connectors
            and not has_templates
        ):
            # If there are no connectors of any kind, delete the document set.
            delete_document_set(document_set_row=document_set, db_session=db_session)
            task_logger.info(
                f"Successfully deleted document set: document_set={document_set_id}"
            )
        else:
            mark_document_set_as_synced(document_set_id, db_session)
            task_logger.info(
                f"Successfully synced document set: document_set={document_set_id}"
            )

        try:
            update_sync_record_status(
                db_session=db_session,
                entity_id=document_set_id,
                sync_type=SyncType.DOCUMENT_SET,
                sync_status=SyncStatus.SUCCESS,
                num_docs_synced=initial_count,
            )
        except Exception:
            task_logger.exception(
                f"update_sync_record_status exceptioned. document_set_id={document_set_id} Resetting document set regardless."
            )

    rds.reset()


def _split_by_memory(document_ids: list[str]) -> list[list[str]]:
    """Parts whose estimated memory stays under the limit. A document over the
    limit gets its own part. Leaves out documents that do not exist."""
    with get_session_with_current_tenant() as db_session:
        entry_counts = get_metadata_entry_counts(db_session, document_ids)
    parts: list[list[str]] = []
    part_bytes = 0
    for document_id, count in entry_counts.items():
        document_bytes = count * _METADATA_ENTRY_BYTES
        if not parts or part_bytes + document_bytes > METADATA_SYNC_MAX_BYTES:
            parts.append([])
            part_bytes = 0
        parts[-1].append(document_id)
        part_bytes += document_bytes
    return parts


def _sync_documents_metadata(document_ids: list[str]) -> list[str]:
    """Syncs the documents in parts of bounded memory. Returns the documents
    whose index write failed."""
    return [
        failed_id
        for part in _split_by_memory(document_ids)
        for failed_id in _sync_part(part)
    ]


def _write_documents(
    document_index: DocumentIndex, update_requests: list[MetadataUpdateRequest]
) -> tuple[list[str], list[str]]:
    """Writes each document in its own request, so an error belongs to one
    document. Returns the documents that failed, and those that a reindex port did
    not copy yet.

    Stops when several fail in a row, because then the index is probably down. The
    order is random, so bad documents next to each other cannot hold back the same
    documents on each pass."""
    failed_ids: list[str] = []
    port_missing_ids: list[str] = []
    failures_in_row = 0
    requests = random.sample(update_requests, len(update_requests))
    for position, request in enumerate(requests):
        try:
            document_index.update([request])
        except SecondaryIndexDocumentMissingError as e:
            # Missing from a still-populating index (FUTURE, or the INSTANT-promoted
            # primary) — defer rather than fail; the fully-populated index's write
            # already committed in the pair.
            port_missing_ids.extend(e.document_ids)
        except Exception:
            task_logger.exception(
                f"Metadata write exceptioned: doc={request.document_ids[0]}"
            )
            failed_ids.extend(request.document_ids)
            failures_in_row += 1
            if failures_in_row < METADATA_SYNC_MAX_FAILURES_IN_ROW:
                continue
            for untried in requests[position + 1 :]:
                failed_ids.extend(untried.document_ids)
            break
        failures_in_row = 0
    return failed_ids, port_missing_ids


def _sync_part(document_ids: list[str]) -> list[str]:
    """Writes the current metadata of the documents to the index and marks the
    written ones synced. Returns the documents whose index write failed."""
    # Phase 1: read DB state, then release the connection — holding a pg
    # transaction across the index I/O pins it for the full retry window
    # and blocks other document writers.
    with get_session_with_current_tenant() as db_session:
        active_search_settings = get_active_search_settings(db_session)
        primary_search_settings = active_search_settings.primary
        # INSTANT reindex-port: the promoted primary is still backfilling. Flag it so
        # an update to a not-yet-copied doc defers below instead of clearing needs_sync
        # (which would let the create-only port reinstall a stale ACL). See update().
        primary_backfill_in_progress = (
            primary_search_settings.port_backfill_source_id is not None
            and port_backfill_has_pending_work(db_session, primary_search_settings.id)
        )
        # Read before the metadata, so a change in between leaves the doc stale.
        docs = get_documents_by_ids(db_session, document_ids)
        synced_as_of = {
            doc.id: doc.last_modified or datetime.now(timezone.utc) for doc in docs
        }
        update_requests = build_metadata_update_requests(db_session, docs)

    if not update_requests:
        return []

    # Client construction can be slow, so it also stays outside the session.
    document_index = get_default_document_index(
        search_settings=primary_search_settings,
        secondary_search_settings=active_search_settings.secondary,
        primary_backfill_in_progress=primary_backfill_in_progress,
    )

    # Phase 2: document-index I/O — no DB connection held.
    failed_ids, port_missing_ids = _write_documents(document_index, update_requests)

    # Phase 3: write back to PG in a fresh transaction.
    # update db last. Worst case = we crash right before this and
    # the sync might repeat again later.
    for document_id in failed_ids:
        synced_as_of.pop(document_id)
    with get_session_with_current_tenant() as db_session:
        mark_documents_as_synced(
            db_session,
            synced_as_of,
            # Defer only if the doc can still be ported; an INVALID/DELETING-only
            # doc's flag would never clear -> swap deadlock, so mark it synced.
            secondary_pending_ids=filter_document_ids_with_indexable_cc_pair(
                db_session, port_missing_ids
            ),
        )

    return failed_ids


def _run_metadata_sync(task: Task, document_ids: list[str], tenant_id: str) -> bool:
    """Syncs the documents and retries the ones that fail. Each failed try marks
    them, so the check for stale documents sends them again if the retry is lost or
    fails too."""
    start = time.monotonic()
    is_last_try = (
        task.max_retries is not None and task.request.retries >= task.max_retries
    )
    failed_ids = document_ids
    try:
        r = get_redis_client(tenant_id=tenant_id)
        task_id = str(task.request.id)
        if is_dropped_metadata_sync_task(r, task_id):
            task_logger.info(
                f"Metadata sync task was dropped: docs={len(document_ids)}"
            )
            return True
        with metadata_sync_task_running(r, task_id, document_ids):
            failed_ids = _sync_documents_metadata(document_ids)
        if failed_ids:
            raise RuntimeError(f"{len(failed_ids)} documents failed to sync")
        forget_metadata_sync_task(r, task_id)
    except Exception as e:
        task_logger.exception(
            f"Metadata sync exceptioned: failed={len(failed_ids)} "
            f"docs={len(document_ids)} first_failed={failed_ids[0]}"
        )
        # A failed write can have changed some chunks after an overlapping sync
        # wrote and stamped the document.
        try:
            with get_session_with_current_tenant() as db_session:
                mark_document_ids_for_sync(db_session, failed_ids)
            forget_metadata_sync_task(
                get_redis_client(tenant_id=tenant_id), str(task.request.id)
            )
        except Exception:
            task_logger.exception("Could not mark the documents of a failed sync")

        if is_last_try:
            task_logger.error(
                f"Metadata sync gave up: failed={len(failed_ids)} "
                f"docs={len(document_ids)}"
            )
            raise

        # Exponential backoff from 2^4 to 2^6 ... i.e. 16, 32, 64
        countdown = 2 ** (task.request.retries + 4)
        retry_kwargs = (
            {"document_ids": failed_ids, "tenant_id": tenant_id}
            if len(failed_ids) < len(document_ids)
            else None
        )
        # this will raise a celery exception
        task.retry(exc=e, countdown=countdown, kwargs=retry_kwargs)

    task_logger.info(
        f"Metadata sync finished: docs={len(document_ids)} "
        f"first_doc={document_ids[0]} elapsed={time.monotonic() - start:.2f}"
    )
    return True


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.DOCUMENT_INDEX_METADATA_SYNC_TASK,
    bind=True,
    max_retries=METADATA_SYNC_MAX_RETRIES,
)
def document_index_metadata_sync_task(
    self: Task,
    document_id: str | None = None,
    *,
    document_ids: list[str] | None = None,
    tenant_id: str,
) -> bool:
    """``document_id``: only in messages that the previous release queued.

    A worker of the previous release fails on ``document_ids``, which drains the
    taskset. It would drop a task name that it does not know, and the fence would
    stay."""
    batch = document_ids or ([document_id] if document_id else [])
    if not batch:
        raise ValueError("A metadata sync task needs documents")
    return _run_metadata_sync(self, batch, tenant_id)
