import traceback
from datetime import datetime, timezone
from typing import Any, cast

from celery import Celery, Task, shared_task
from celery.exceptions import SoftTimeLimitExceeded
from pydantic import ValidationError
from redis import Redis
from redis.lock import Lock as RedisLock
from sqlalchemy.orm import Session

from onyx.background.celery.apps.app_base import task_logger
from onyx.background.celery.celery_redis import (
    celery_get_broker_client,
    celery_get_queue_length,
    celery_get_queued_task_ids,
)
from onyx.background.celery.check_requests import (
    clear_check_request,
    repeat_check_if_requested,
)
from onyx.background.celery.tasks.shared.prune_records import (
    reset_prune_and_cancel_sync_record,
)
from onyx.configs.app_configs import DOCUMENT_INDEX_SYNC_MAX_TASKS, JOB_TIMEOUT
from onyx.configs.constants import (
    CELERY_GENERIC_BEAT_LOCK_TIMEOUT,
    OnyxCeleryQueues,
    OnyxCeleryTask,
    OnyxRedisConstants,
    OnyxRedisLocks,
    OnyxRedisSignals,
)
from onyx.db.connector import (
    delete_connector_row__no_commit,
    fetch_connector_by_id,
)
from onyx.db.connector_credential_pair import (
    add_deletion_failure_message,
    delete_connector_credential_pair__no_commit,
    get_connector_credential_pair_from_id,
    get_connector_credential_pairs,
)
from onyx.db.document import (
    count_documents_by_cc_pair_ids,
    delete_all_documents_by_connector_credential_pair__no_commit,
    without_connector_owned_files,
)
from onyx.db.document_set import (
    delete_document_set_cc_pair_relationship__no_commit,
    lock_template_after_its_document_sets__no_commit,
    mark_template_document_sets_dirty__no_commit,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    ConnectorCredentialPairStatus,
    IndexingStatus,
    SyncStatus,
    SyncType,
)
from onyx.db.hierarchy import cleanup_unowned_hierarchy_nodes
from onyx.db.index_attempt import delete_index_attempts, get_recent_attempts_for_cc_pair
from onyx.db.models import Connector
from onyx.db.permission_sync_attempt import (
    cancel_open_doc_permission_sync_attempt,
    cancel_open_external_group_sync_attempt,
    delete_doc_permission_sync_attempts__no_commit,
    delete_external_group_permission_sync_attempts__no_commit,
    get_open_doc_permission_sync_attempt,
    get_open_external_group_sync_attempt,
)
from onyx.db.personal_index import is_template
from onyx.db.port_attempt import get_active_port_attempt, request_port_cancel
from onyx.db.search_settings import get_all_search_settings
from onyx.db.sync_record import (
    cleanup_sync_records,
    insert_sync_record,
    update_sync_record_status,
)
from onyx.db.tag import delete_orphan_tags__no_commit
from onyx.file_store.staging import delete_files_best_effort
from onyx.redis.redis_connector import RedisConnector
from onyx.redis.redis_connector_delete import (
    RedisConnectorDelete,
    RedisConnectorDeletePayload,
)
from onyx.redis.redis_hierarchy import invalidate_hierarchy_cache_for_source
from onyx.redis.redis_pool import get_redis_client, get_redis_replica_client
from onyx.redis.redis_tenant_work_gating import maybe_mark_tenant_active
from onyx.redis.tenant_redis_client import TenantRedisClient
from onyx.server.metrics.deletion_metrics import (
    inc_deletion_blocked,
    inc_deletion_completed,
    inc_deletion_fence_reset,
    inc_deletion_started,
    observe_deletion_taskset_duration,
)
from onyx.utils.variable_functionality import (
    fetch_versioned_implementation_with_fallback,
    noop_fallback,
)


class TaskDependencyError(RuntimeError):
    """Raised to the caller to indicate dependent tasks are running that would interfere
    with connector deletion."""


def connector_goes_with_last_pair(connector: Connector) -> bool:
    """Whether the deletion of a connector's last pair deletes the connector.
    A personal index template stays when its last user disconnects; only an
    admin's template delete (``deleting_at``) removes it."""
    return not is_template(connector) or connector.deleting_at is not None


def revoke_tasks_blocking_deletion(
    redis_connector: RedisConnector, db_session: Session, app: Celery
) -> None:
    search_settings_list = get_all_search_settings(db_session)
    for search_settings in search_settings_list:
        try:
            recent_index_attempts = get_recent_attempts_for_cc_pair(
                cc_pair_id=redis_connector.cc_pair_id,
                search_settings_id=search_settings.id,
                limit=1,
                db_session=db_session,
                ignore_backfill=False,
            )
            if (
                recent_index_attempts
                and recent_index_attempts[0].status == IndexingStatus.IN_PROGRESS
                and recent_index_attempts[0].celery_task_id
            ):
                app.control.revoke(recent_index_attempts[0].celery_task_id)
                task_logger.info(
                    f"Revoked indexing task {recent_index_attempts[0].celery_task_id}."
                )
        except Exception:
            task_logger.exception("Exception while revoking indexing task")

    try:
        permission_sync_attempt = get_open_doc_permission_sync_attempt(
            redis_connector.cc_pair_id, db_session
        )
        if permission_sync_attempt and permission_sync_attempt.celery_task_id:
            app.control.revoke(permission_sync_attempt.celery_task_id)
            task_logger.info(
                f"Revoked permissions sync task {permission_sync_attempt.celery_task_id}."
            )
    except Exception:
        task_logger.exception("Exception while revoking permissions sync task")

    try:
        prune_payload = redis_connector.prune.payload
        if prune_payload and prune_payload.celery_task_id:
            app.control.revoke(prune_payload.celery_task_id)
            task_logger.info(f"Revoked pruning task {prune_payload.celery_task_id}.")
    except Exception:
        task_logger.exception("Exception while revoking pruning task")

    try:
        group_sync_attempt = get_open_external_group_sync_attempt(
            redis_connector.cc_pair_id, db_session
        )
        if group_sync_attempt and group_sync_attempt.celery_task_id:
            app.control.revoke(group_sync_attempt.celery_task_id)
            task_logger.info(
                f"Revoked external group sync task {group_sync_attempt.celery_task_id}."
            )
    except Exception:
        task_logger.exception("Exception while revoking external group sync task")


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CHECK_FOR_CONNECTOR_DELETION,
    ignore_result=True,
    soft_time_limit=JOB_TIMEOUT,
    trail=False,
    bind=True,
)
def check_for_connector_deletion_task(self: Task, *, tenant_id: str) -> bool | None:
    r = get_redis_client()
    r_replica = get_redis_replica_client()

    lock_beat: RedisLock = r.lock(
        OnyxRedisLocks.CHECK_CONNECTOR_DELETION_BEAT_LOCK,
        timeout=CELERY_GENERIC_BEAT_LOCK_TIMEOUT,
    )

    # Prevent this task from overlapping with itself
    if not lock_beat.acquire(blocking=False):
        return None

    try:
        clear_check_request(OnyxCeleryTask.CHECK_FOR_CONNECTOR_DELETION, tenant_id)

        lock_beat.reacquire()
        if not r.exists(OnyxRedisSignals.BLOCK_VALIDATE_CONNECTOR_DELETION_FENCES):
            # clear fences that don't have associated celery tasks in progress
            try:
                r_celery = celery_get_broker_client(self.app)
                validate_connector_deletion_fences(
                    tenant_id, r, r_replica, r_celery, lock_beat
                )
            except Exception:
                task_logger.exception(
                    "Exception while validating connector deletion fences"
                )

            r.set(OnyxRedisSignals.BLOCK_VALIDATE_CONNECTOR_DELETION_FENCES, 1, ex=300)

        cc_pair_ids: list[int] = []
        deleting_cc_pair_ids: set[int] = set()
        with get_session_with_current_tenant() as db_session:
            cc_pairs = get_connector_credential_pairs(db_session)
            for cc_pair in cc_pairs:
                cc_pair_ids.append(cc_pair.id)
                if cc_pair.status == ConnectorCredentialPairStatus.DELETING:
                    deleting_cc_pair_ids.add(cc_pair.id)

        # Tenant-work-gating hook: mark only when at least one cc_pair is in
        # DELETING status. Marking on bare cc_pair existence would keep
        # nearly every tenant in the active set since most have cc_pairs
        # but almost none are actively being deleted on any given cycle.
        if deleting_cc_pair_ids:
            maybe_mark_tenant_active(tenant_id, caller="connector_deletion")

        for cc_pair_id in cc_pair_ids:
            with get_session_with_current_tenant() as db_session:
                redis_connector = RedisConnector(tenant_id, cc_pair_id)
                try:
                    try_generate_document_cc_pair_cleanup_tasks(
                        self.app, cc_pair_id, db_session, lock_beat, tenant_id
                    )
                except TaskDependencyError as e:
                    # this means we wanted to start deleting but dependent tasks were running
                    # on the first error, we set a stop signal and revoke the dependent tasks
                    # on subsequent errors, we hard reset blocking fences after our specified timeout
                    # is exceeded
                    task_logger.info(str(e))

                    # Keyed on the timeout, not the fence: a pause sets the
                    # fence too, and must not skip the revoke and the wait.
                    if not redis_connector.stop.timeout_set:
                        task_logger.info("Revoking any tasks blocking deletion.")
                        revoke_tasks_blocking_deletion(
                            redis_connector, db_session, self.app
                        )
                        redis_connector.stop.set_fence(True)
                        redis_connector.stop.set_timeout()
                    else:
                        # stop signal already set
                        if redis_connector.stop.timed_out:
                            task_logger.info(
                                "Timed out waiting for tasks blocking deletion. Resetting blocking fences."
                            )

                            reset_prune_and_cancel_sync_record(
                                redis_connector, db_session
                            )
                            cancel_open_doc_permission_sync_attempt(
                                cc_pair_id,
                                db_session,
                                reason="Canceled: the connector is being deleted",
                            )
                            cancel_open_external_group_sync_attempt(
                                cc_pair_id,
                                db_session,
                                reason="Canceled: the connector is being deleted",
                            )
                        else:
                            pass
                else:
                    # Deletion no longer waits on other tasks, so clear the stop
                    # signal it set. Another pair's signal belongs to its pause.
                    if cc_pair_id in deleting_cc_pair_ids:
                        redis_connector.stop.set_fence(False)
                        redis_connector.stop.clear_timeout()

        lock_beat.reacquire()
        keys = cast(set[Any], r_replica.smembers(OnyxRedisConstants.ACTIVE_FENCES))
        for key in keys:
            key_bytes = cast(bytes, key)

            if not r.exists(key_bytes):
                r.srem(OnyxRedisConstants.ACTIVE_FENCES, key_bytes)
                continue

            key_str = key_bytes.decode("utf-8")
            if key_str.startswith(RedisConnectorDelete.FENCE_PREFIX):
                monitor_connector_deletion_taskset(
                    tenant_id, key_bytes, r, self.app, lock_beat
                )
    except SoftTimeLimitExceeded:
        task_logger.info(
            "Soft time limit exceeded, task is being terminated gracefully."
        )
    except Exception:
        task_logger.exception("Unexpected exception during connector deletion check")
    finally:
        if lock_beat.owned():
            lock_beat.release()

    repeat_check_if_requested(
        self.app, OnyxCeleryTask.CHECK_FOR_CONNECTOR_DELETION, tenant_id
    )

    return True


def try_generate_document_cc_pair_cleanup_tasks(
    app: Celery,
    cc_pair_id: int,
    db_session: Session,
    lock_beat: RedisLock,
    tenant_id: str,
) -> int | None:
    """Returns an int if syncing is needed. The int represents the number of docs queued.
    Note that syncing can still be required even if the number of docs queued is zero.
    Returns None if no syncing is required.

    Will raise TaskDependencyError if dependent tasks such as indexing and pruning are
    still running. In our case, the caller reacts by setting a stop signal in Redis to
    exit those tasks as quickly as possible.
    """

    lock_beat.reacquire()

    redis_connector = RedisConnector(tenant_id, cc_pair_id)

    # don't generate sync tasks if tasks are still pending
    if redis_connector.delete.fenced:
        return None

    # we need to load the state of the object inside the fence
    # to avoid a race condition with db.commit/fence deletion
    # at the end of this taskset
    cc_pair = get_connector_credential_pair_from_id(
        db_session=db_session,
        cc_pair_id=cc_pair_id,
    )
    if not cc_pair:
        return None

    if cc_pair.status != ConnectorCredentialPairStatus.DELETING:
        cleanup_sync_records(
            db_session=db_session,
            entity_id=cc_pair_id,
            sync_type=SyncType.CONNECTOR_DELETION,
        )
        return None

    redis_connector.delete.set_active()
    fence_payload = RedisConnectorDeletePayload(
        num_docs_queued=None,
        submitted=datetime.now(timezone.utc),
    )

    redis_connector.delete.set_fence(fence_payload)

    try:
        # do not proceed if connector indexing or connector pruning are running
        search_settings_list = get_all_search_settings(db_session)
        for search_settings in search_settings_list:
            recent_index_attempts = get_recent_attempts_for_cc_pair(
                cc_pair_id=cc_pair_id,
                search_settings_id=search_settings.id,
                limit=1,
                db_session=db_session,
                ignore_backfill=False,
            )
            if (
                recent_index_attempts
                and recent_index_attempts[0].status == IndexingStatus.IN_PROGRESS
            ):
                inc_deletion_blocked(tenant_id, "indexing")
                raise TaskDependencyError(
                    "Connector deletion - Delayed (indexing in progress): "
                    f"cc_pair={cc_pair_id} "
                    f"search_settings={search_settings.id}"
                )

            # A running port could re-add docs we're deleting (create-only write).
            # request_port_cancel asks it to stop but leaves it active, so
            # get_active_port_attempt keeps returning it until the port acks terminal
            # after its last write — making cleanup the last writer. A dead port is
            # failed by the stall watchdog.
            active_port = get_active_port_attempt(
                db_session, cc_pair_id, search_settings.id
            )
            if active_port is not None:
                request_port_cancel(db_session, active_port.id)
                inc_deletion_blocked(tenant_id, "port")
                raise TaskDependencyError(
                    "Connector deletion - Delayed (waiting for in-progress port to stop): "
                    f"cc_pair={cc_pair_id} "
                    f"search_settings={search_settings.id}"
                )

        if redis_connector.prune.fenced:
            inc_deletion_blocked(tenant_id, "pruning")
            raise TaskDependencyError(
                f"Connector deletion - Delayed (pruning in progress): cc_pair={cc_pair_id}"
            )

        if get_open_doc_permission_sync_attempt(cc_pair_id, db_session) is not None:
            inc_deletion_blocked(tenant_id, "permissions")
            raise TaskDependencyError(
                f"Connector deletion - Delayed (permissions in progress): cc_pair={cc_pair_id}"
            )

        redis_connector.delete.taskset_clear()

        # Queue the first batch. The monitor queues the rest as each one drains.
        docs_remaining = count_documents_by_cc_pair_ids(db_session, [cc_pair_id]).get(
            cc_pair_id, 0
        )
        task_logger.info(
            f"RedisConnectorDeletion.generate_tasks starting. cc_pair={cc_pair_id}"
        )
        docs_queued = redis_connector.delete.generate_tasks(
            app,
            db_session,
            lock_beat,
            cc_pair.connector_id,
            cc_pair.credential_id,
            DOCUMENT_INDEX_SYNC_MAX_TASKS,
        )

        try:
            insert_sync_record(
                db_session=db_session,
                entity_id=cc_pair_id,
                sync_type=SyncType.CONNECTOR_DELETION,
            )
        except Exception:
            task_logger.exception("insert_sync_record exceptioned.")

    except TaskDependencyError:
        redis_connector.delete.set_fence(None)
        raise
    except Exception:
        task_logger.exception("Unexpected exception")
        redis_connector.delete.set_fence(None)
        return None
    else:
        # Currently we are allowing the sync to proceed with 0 tasks.
        # It's possible for sets/groups to be generated initially with no entries
        # and they still need to be marked as up to date.
        # if docs_queued == 0:
        #     return 0

        task_logger.info(
            f"RedisConnectorDeletion.generate_tasks finished. cc_pair={cc_pair_id} docs_queued={docs_queued}"
        )

        # set this only after all tasks have been added
        fence_payload.num_docs_queued = docs_queued
        fence_payload.docs_remaining = docs_remaining
        redis_connector.delete.set_fence(fence_payload)
        inc_deletion_started(tenant_id)

    return docs_queued


def monitor_connector_deletion_taskset(
    tenant_id: str,
    key_bytes: bytes,
    r: TenantRedisClient,
    celery_app: Celery,
    lock_beat: RedisLock,
) -> None:
    fence_key = key_bytes.decode("utf-8")
    cc_pair_id_str = RedisConnector.get_id_from_fence_key(fence_key)
    if cc_pair_id_str is None:
        task_logger.warning(f"could not parse cc_pair_id from {fence_key}")
        return

    cc_pair_id = int(cc_pair_id_str)

    redis_connector = RedisConnector(tenant_id, cc_pair_id)

    fence_data = redis_connector.delete.payload
    if not fence_data:
        task_logger.warning(
            f"Connector deletion - fence payload invalid: cc_pair={cc_pair_id}"
        )
        return

    if fence_data.num_docs_queued is None:
        return

    # Check if the taskset still exists in Redis without reading its size.
    # redis.exists() is O(1) and very cheap, whereas scard() on 150k+ items OOMKills.
    if r.exists(redis_connector.delete.taskset_key):
        with get_session_with_current_tenant() as db_session:
            update_sync_record_status(
                db_session=db_session,
                entity_id=cc_pair_id,
                sync_type=SyncType.CONNECTOR_DELETION,
                sync_status=SyncStatus.IN_PROGRESS,
                num_docs_synced=fence_data.num_docs_queued,
            )
        return

    with get_session_with_current_tenant() as db_session:
        cc_pair = get_connector_credential_pair_from_id(
            db_session=db_session,
            cc_pair_id=cc_pair_id,
        )
        credential_id_to_delete: int | None = None
        connector_id_to_delete: int | None = None
        if not cc_pair:
            task_logger.warning(
                f"Connector deletion - cc_pair not found: cc_pair={cc_pair_id}"
            )
            return

        docs_remaining = count_documents_by_cc_pair_ids(db_session, [cc_pair_id]).get(
            cc_pair_id, 0
        )
        # a fence written before batching existed carries no baseline
        made_progress = (
            fence_data.docs_remaining is None
            or docs_remaining < fence_data.docs_remaining
        )
        if docs_remaining and made_progress:
            redis_connector.delete.set_active()
            docs_queued = redis_connector.delete.generate_tasks(
                celery_app,
                db_session,
                lock_beat,
                cc_pair.connector_id,
                cc_pair.credential_id,
                DOCUMENT_INDEX_SYNC_MAX_TASKS,
            )
            fence_data.num_docs_queued += docs_queued
            fence_data.docs_remaining = docs_remaining
            redis_connector.delete.set_fence(fence_data)
            task_logger.info(
                f"Connector deletion - queued next batch: cc_pair={cc_pair_id} "
                f"docs_queued={docs_queued} docs_remaining={docs_remaining}"
            )
            return

        try:
            if docs_remaining:
                task_logger.warning(
                    "Connector deletion - the last batch did not lower the linked document count. "
                    "Clearing the current deletion attempt and allowing deletion to restart: "
                    f"cc_pair={cc_pair_id} "
                    f"docs_deleted={fence_data.num_docs_queued} "
                    f"docs_remaining={docs_remaining}"
                )

                # We don't want to waive off why we get into this state, but resetting
                # our attempt and letting the deletion restart is a good way to recover
                redis_connector.delete.reset()
                raise RuntimeError(
                    "Connector deletion - the last batch did not lower the linked document count"
                )

            delete_index_attempts(
                db_session=db_session,
                cc_pair_id=cc_pair_id,
            )

            delete_doc_permission_sync_attempts__no_commit(
                db_session=db_session,
                cc_pair_id=cc_pair_id,
            )
            delete_external_group_permission_sync_attempts__no_commit(
                db_session=db_session,
                cc_pair_id=cc_pair_id,
            )

            if is_template(cc_pair.connector):
                # The template row goes with its links when this was its last
                # pair: the next sync deletes a set left empty. Document set
                # rows lock before their pair links and the template row, the
                # order of the sync monitor and of a document set edit. A set
                # of a template that stays only syncs again.
                mark_template_document_sets_dirty__no_commit(
                    db_session, [cc_pair.connector_id]
                )
            delete_document_set_cc_pair_relationship__no_commit(
                db_session=db_session,
                connector_id=cc_pair.connector_id,
                credential_id=cc_pair.credential_id,
            )

            cleanup_user_groups = fetch_versioned_implementation_with_fallback(
                "onyx.db.user_group",
                "delete_user_group_cc_pair_relationship__no_commit",
                noop_fallback,
            )
            cleanup_user_groups(
                cc_pair_id=cc_pair_id,
                db_session=db_session,
            )

            # best-effort bounded orphan tag cleanup; a full drain would balloon
            # this transaction, remaining orphans are swept by the pruning monitor
            delete_orphan_tags__no_commit(db_session)

            # Store IDs before potentially expiring cc_pair
            connector_id_to_delete = cc_pair.connector_id
            credential_id_to_delete = cc_pair.credential_id
            source = cc_pair.connector.source

            # Explicitly delete document by connector credential pair records before deleting the connector
            # This is needed because connector_id is a primary key in that table and cascading deletes won't work
            delete_all_documents_by_connector_credential_pair__no_commit(
                db_session=db_session,
                connector_id=connector_id_to_delete,
                credential_id=credential_id_to_delete,
            )

            # Flush to ensure document deletion happens before connector deletion
            db_session.flush()

            # Expire the cc_pair to ensure SQLAlchemy doesn't try to manage its state
            # related to the deleted DocumentByConnectorCredentialPair during commit
            db_session.expire(cc_pair)

            # finally, delete the cc-pair
            delete_connector_credential_pair__no_commit(
                db_session=db_session,
                connector_id=connector_id_to_delete,
                credential_id=credential_id_to_delete,
            )
            # Join rows cascade off the cc_pair; drop nodes no other connector still owns.
            db_session.flush()
            deleted_raw_ids, reparented_nodes = cleanup_unowned_hierarchy_nodes(
                db_session=db_session,
                source=source,
                commit=False,
            )
            # if there are no credentials left, delete the connector
            released_file_ids: list[str] = []
            connector = fetch_connector_by_id(
                db_session=db_session,
                connector_id=connector_id_to_delete,
            )
            if connector is not None and is_template(connector):
                # The template row lock, as a template delete takes it: a
                # delete that ran meanwhile has committed deleting_at, or
                # sees this pair gone and deletes the row itself.
                connector, _set_ids = lock_template_after_its_document_sets__no_commit(
                    db_session, connector_id_to_delete
                )
                mark_template_document_sets_dirty__no_commit(
                    db_session, [connector_id_to_delete]
                )
            if not connector:
                task_logger.info(
                    "Connector deletion - Connector already deleted, skipping connector cleanup"
                )
            elif not connector_goes_with_last_pair(connector):
                task_logger.info(
                    "Connector deletion - Keeping personal index template %s",
                    connector.id,
                )
            elif not len(connector.credentials):
                task_logger.info(
                    "Connector deletion - Found no credentials left for connector, deleting connector"
                )
                # A File connector owns its uploads; they go with its row.
                released_file_ids = connector.connector_specific_config.get(
                    "file_locations", []
                )
                delete_connector_row__no_commit(db_session, connector)
            db_session.commit()
            delete_files_best_effort(
                without_connector_owned_files(db_session, released_file_ids),
                context="connector deletion",
            )

            fetch_versioned_implementation_with_fallback(
                "onyx.background.celery.tasks.doc_permission_syncing.checkpointer",
                "delete_doc_sync_checkpoint",
                noop_fallback,
            )(cc_pair_id)
            fetch_versioned_implementation_with_fallback(
                "onyx.external_permissions.email_aliases",
                "delete_email_aliases_sync_state",
                noop_fallback,
            )(cc_pair_id)

            if deleted_raw_ids or reparented_nodes:
                for attempt in range(3):
                    try:
                        invalidate_hierarchy_cache_for_source(r, source)
                        break
                    except Exception:
                        if attempt == 2:
                            task_logger.exception(
                                "Connector deletion - failed to invalidate hierarchy node cache: "
                                f"cc_pair={cc_pair_id}"
                            )
                task_logger.info(
                    f"Connector deletion hierarchy cleanup: cc_pair={cc_pair_id} "
                    f"nodes_deleted={len(deleted_raw_ids)} "
                    f"nodes_reparented={len(reparented_nodes)}"
                )

            update_sync_record_status(
                db_session=db_session,
                entity_id=cc_pair_id,
                sync_type=SyncType.CONNECTOR_DELETION,
                sync_status=SyncStatus.SUCCESS,
                num_docs_synced=fence_data.num_docs_queued,
            )

            duration = (
                datetime.now(timezone.utc) - fence_data.submitted
            ).total_seconds()
            observe_deletion_taskset_duration(tenant_id, "success", duration)
            inc_deletion_completed(tenant_id, "success")

        except Exception as e:
            db_session.rollback()
            stack_trace = traceback.format_exc()
            error_message = f"Error: {str(e)}\n\nStack Trace:\n{stack_trace}"
            add_deletion_failure_message(db_session, cc_pair_id, error_message)

            update_sync_record_status(
                db_session=db_session,
                entity_id=cc_pair_id,
                sync_type=SyncType.CONNECTOR_DELETION,
                sync_status=SyncStatus.FAILED,
                num_docs_synced=fence_data.num_docs_queued,
            )

            task_logger.exception(
                f"Connector deletion exceptioned: "
                f"cc_pair={cc_pair_id} connector={connector_id_to_delete} credential={credential_id_to_delete}"
            )
            duration = (
                datetime.now(timezone.utc) - fence_data.submitted
            ).total_seconds()
            observe_deletion_taskset_duration(tenant_id, "failure", duration)
            inc_deletion_completed(tenant_id, "failure")
            raise e

    task_logger.info(
        f"Connector deletion succeeded: "
        f"cc_pair={cc_pair_id} "
        f"connector={connector_id_to_delete} "
        f"credential={credential_id_to_delete} "
        f"docs_deleted={fence_data.num_docs_queued}"
    )

    redis_connector.delete.reset()


def validate_connector_deletion_fences(
    tenant_id: str,
    r: TenantRedisClient,
    r_replica: TenantRedisClient,
    r_celery: Redis,
    lock_beat: RedisLock,
) -> None:
    # building lookup table can be expensive, so we won't bother
    # validating until the queue is small
    CONNECTION_DELETION_VALIDATION_MAX_QUEUE_LEN = 1024

    queue_len = celery_get_queue_length(OnyxCeleryQueues.CONNECTOR_DELETION, r_celery)
    if queue_len > CONNECTION_DELETION_VALIDATION_MAX_QUEUE_LEN:
        return

    queued_upsert_tasks = celery_get_queued_task_ids(
        OnyxCeleryQueues.CONNECTOR_DELETION, r_celery
    )

    lock_beat.reacquire()
    keys = cast(set[Any], r_replica.smembers(OnyxRedisConstants.ACTIVE_FENCES))
    for key in keys:
        key_bytes = cast(bytes, key)
        key_str = key_bytes.decode("utf-8")
        if not key_str.startswith(RedisConnectorDelete.FENCE_PREFIX):
            continue

        validate_connector_deletion_fence(
            tenant_id,
            key_bytes,
            queued_upsert_tasks,
            r,
        )

        lock_beat.reacquire()

    return


def validate_connector_deletion_fence(
    tenant_id: str,
    key_bytes: bytes,
    queued_upsert_tasks: set[str],
    r: TenantRedisClient,
) -> None:
    """Checks for the error condition where an indexing fence is set but the associated celery tasks don't exist.
    This can happen if the indexing worker hard crashes or is terminated.
    Being in this bad state means the fence will never clear without help, so this function
    gives the help.

    How this works:
    1. This function renews the active signal with a 5 minute TTL under the following conditions
    1.2. When the task is seen in the redis queue
    1.3. When the task is seen in the reserved / prefetched list

    2. Externally, the active signal is renewed when:
    2.1. The fence is created
    2.2. The indexing watchdog checks the spawned task.

    3. The TTL allows us to get through the transitions on fence startup
    and when the task starts executing.

    More TTL clarification: it is seemingly impossible to exactly query Celery for
    whether a task is in the queue or currently executing.
    1. An unknown task id is always returned as state PENDING.
    2. Redis can be inspected for the task id, but the task id is gone between the time a worker receives the task
    and the time it actually starts on the worker.

    queued_tasks: the celery queue of lightweight permission sync tasks
    reserved_tasks: prefetched tasks for sync task generator
    """
    fence_key = key_bytes.decode("utf-8")
    cc_pair_id_str = RedisConnector.get_id_from_fence_key(fence_key)
    if cc_pair_id_str is None:
        task_logger.warning(
            f"validate_connector_deletion_fence - could not parse id from {fence_key}"
        )
        return

    cc_pair_id = int(cc_pair_id_str)
    redis_connector = RedisConnector(tenant_id, int(cc_pair_id))

    if not redis_connector.delete.fenced:
        return

    # in the cloud, the payload format may have changed ...
    # it's a little sloppy, but just reset the fence for now if that happens
    # TODO: add intentional cleanup/abort logic
    try:
        payload = redis_connector.delete.payload
    except ValidationError:
        task_logger.exception(
            "validate_connector_deletion_fence - "
            "Resetting fence because fence schema is out of date: "
            f"cc_pair={cc_pair_id} "
            f"fence={fence_key}"
        )

        redis_connector.delete.reset()
        return

    if not payload:
        return

    # look up every task in the current taskset in the celery queue
    # every entry in the taskset should have an associated entry in the celery task queue
    # because we get the celery tasks first, the entries in our own permissions taskset
    # should be roughly a subset of the tasks in celery

    # TODO: if the number of tasks in celery is much lower than than the taskset length
    # we might be able to shortcut the lookup since by definition some of the tasks
    # must not exist in celery.

    tasks_scanned = 0
    tasks_not_in_celery = 0  # a non-zero number after completing our check is bad

    for member in r.sscan_iter(redis_connector.delete.taskset_key):
        tasks_scanned += 1

        member_str = member.decode("utf-8")
        if member_str in queued_upsert_tasks:
            continue

        tasks_not_in_celery += 1

    task_logger.info(
        f"validate_connector_deletion_fence task check: tasks_scanned={tasks_scanned} tasks_not_in_celery={tasks_not_in_celery}"
    )

    if tasks_scanned > 0 and tasks_not_in_celery == 0:
        redis_connector.delete.set_active()
        return

    # we may want to enable this check if using the active task list somehow isn't good enough
    # if redis_connector_index.generator_locked():
    #     logger.info(f"{payload.celery_task_id} is currently executing.")

    # if we get here, we didn't find any direct indication that the associated celery tasks exist,
    # but they still might be there due to gaps in our ability to check states during transitions
    # Checking the active signal safeguards us against these transition periods
    # (which has a duration that allows us to bridge those gaps)
    if redis_connector.delete.active():
        return

    # celery tasks don't exist and the active signal has expired, possibly due to a crash. Clean it up.
    task_logger.warning(
        "validate_connector_deletion_fence - "
        "Resetting fence because no associated celery tasks were found: "
        f"cc_pair={cc_pair_id} "
        f"fence={fence_key}"
    )

    inc_deletion_fence_reset(tenant_id)
    redis_connector.delete.reset()
    return
