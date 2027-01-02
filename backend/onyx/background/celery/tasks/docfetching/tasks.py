import multiprocessing
import os
import time
import traceback
from time import sleep

import psutil
from celery import Celery, Task, shared_task

from onyx.background.celery.apps.app_base import task_logger
from onyx.background.celery.memory_monitoring import (
    emit_process_memory,
    start_memory_observer,
    stop_memory_observer,
)
from onyx.background.celery.tasks.docfetching.worker_shutdown import (
    is_worker_shutting_down,
    wait_for_worker_shutdown,
)
from onyx.background.celery.tasks.docprocessing.heartbeat import (
    start_heartbeat,
    stop_heartbeat,
)
from onyx.background.celery.tasks.docprocessing.tasks import ConnectorIndexingLogBuilder
from onyx.background.celery.tasks.docprocessing.utils import IndexingCallback
from onyx.background.celery.tasks.models import (
    DocProcessingContext,
    IndexingWatchdogTerminalStatus,
    SimpleJobResult,
)
from onyx.background.indexing.job_client import (
    SimpleJob,
    SimpleJobClient,
    SimpleJobException,
)
from onyx.background.indexing.run_docfetching import (
    mark_attempt_failed_unless_terminal,
    run_docfetching_entrypoint,
)
from onyx.configs.app_configs import INDEXING_WORKER_MEMORY_LIMIT_MB
from onyx.configs.constants import (
    CELERY_INDEXING_WATCHDOG_CONNECTOR_TIMEOUT,
    CELERY_INDEXING_WATCHDOG_SIGTERM_GRACE_SECONDS,
    OnyxCeleryTask,
)
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.db.connector_credential_pair import get_connector_credential_pair_from_id
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ConnectorCredentialPairStatus, IndexingStatus
from onyx.db.index_attempt import (
    IndexAttemptAlreadyStartedError,
    get_index_attempt,
    mark_attempt_canceled,
    mark_attempt_failed,
    mark_attempt_interrupted,
)
from onyx.db.indexing_coordination import IndexingCoordination
from onyx.redis.redis_connector import RedisConnector
from onyx.server.metrics.connector_health_metrics import on_index_attempt_status_change
from onyx.utils.fleet_telemetry import EXIT_FLUSH_SECONDS, stop_telemetry
from onyx.utils.logger import setup_logger
from onyx.utils.os_reaper import reap_children_before_exit
from onyx.utils.variable_functionality import global_version
from shared_configs.configs import SENTRY_CELERY_TRACES_SAMPLE_RATE, SENTRY_DSN

logger = setup_logger()

WATCHDOG_POLL_SECONDS = 5.0
SHUTDOWN_SIGNAL_GRACE_SECONDS = 2.0


def _verify_indexing_attempt(
    index_attempt_id: int,
    cc_pair_id: int,
    search_settings_id: int,
) -> None:
    """
    Verify that the indexing attempt exists and is in the correct state.
    """

    with get_session_with_current_tenant() as db_session:
        attempt = get_index_attempt(db_session, index_attempt_id)

        if not attempt:
            raise SimpleJobException(
                f"docfetching_task - IndexAttempt not found: attempt_id={index_attempt_id}",
                code=IndexingWatchdogTerminalStatus.FENCE_NOT_FOUND.code,
            )

        if attempt.connector_credential_pair_id != cc_pair_id:
            raise SimpleJobException(
                f"docfetching_task - CC pair mismatch: expected={cc_pair_id} actual={attempt.connector_credential_pair_id}",
                code=IndexingWatchdogTerminalStatus.FENCE_MISMATCH.code,
            )

        if attempt.search_settings_id != search_settings_id:
            raise SimpleJobException(
                f"docfetching_task - Search settings mismatch: expected={search_settings_id} actual={attempt.search_settings_id}",
                code=IndexingWatchdogTerminalStatus.FENCE_MISMATCH.code,
            )

        if attempt.status not in [
            IndexingStatus.NOT_STARTED,
            IndexingStatus.IN_PROGRESS,
        ]:
            raise SimpleJobException(
                f"docfetching_task - Invalid attempt status: attempt_id={index_attempt_id} status={attempt.status}",
                code=IndexingWatchdogTerminalStatus.FENCE_MISMATCH.code,
            )

        if IndexingCoordination.check_cancellation_requested(
            db_session, index_attempt_id
        ):
            raise SimpleJobException(
                f"docfetching_task - Cancellation requested: attempt_id={index_attempt_id}",
                code=IndexingWatchdogTerminalStatus.BLOCKED_BY_STOP_SIGNAL.code,
            )

    logger.info(
        "docfetching_task - IndexAttempt verified: attempt_id=%s cc_pair=%s search_settings=%s",
        index_attempt_id,
        cc_pair_id,
        search_settings_id,
    )


def _is_duplicate_delivery(index_attempt_id: int) -> bool:
    """Whether another delivery of this task already started the attempt.

    A worker acks a docfetching task when a thread starts it, not when the
    worker reserves it. A reserved task that waits past the broker's
    visibility_timeout is delivered again, so two workers can hold it.
    """
    try:
        with get_session_with_current_tenant() as db_session:
            attempt = get_index_attempt(db_session, index_attempt_id)
            return attempt is not None and attempt.status != IndexingStatus.NOT_STARTED
    except Exception:
        # The spawned process checks again under the row lock.
        task_logger.exception(
            "Could not check for a duplicate delivery: attempt=%s", index_attempt_id
        )
        return False


def docfetching_task(
    app: Celery,
    index_attempt_id: int,
    cc_pair_id: int,
    search_settings_id: int,
    is_ee: bool,
    tenant_id: str,
) -> None:
    """
    This function is run in a SimpleJob as a new process. It is responsible for validating
    some stuff, but basically it just calls run_indexing_entrypoint.

    NOTE: if an exception is raised out of this task, the primary worker will detect
    that the task transitioned to a "READY" state but the generator_complete_key doesn't exist.
    This will cause the primary worker to abort the indexing attempt and clean up.
    """

    heartbeat_thread, stop_event = start_heartbeat(index_attempt_id)
    # One-shot allocation-site report if memory nears the watchdog limit
    memory_observer = start_memory_observer(index_attempt_id)
    try:
        _docfetching_task(
            app, index_attempt_id, cc_pair_id, search_settings_id, is_ee, tenant_id
        )
    finally:
        stop_memory_observer(memory_observer)
        stop_heartbeat(heartbeat_thread, stop_event)  # Stop heartbeat before exiting


def _docfetching_task(
    app: Celery,
    index_attempt_id: int,
    cc_pair_id: int,
    search_settings_id: int,
    is_ee: bool,
    tenant_id: str,
) -> None:
    # Since connector_indexing_proxy_task spawns a new process using this function as
    # the entrypoint, we init Sentry here.
    if SENTRY_DSN:
        from onyx.configs.sentry import init_sentry
        from onyx.utils.telemetry import get_or_generate_uuid

        init_sentry(
            traces_sample_rate=SENTRY_CELERY_TRACES_SAMPLE_RATE,
            instance_id_resolver=get_or_generate_uuid,
        )
    else:
        logger.debug("Sentry DSN not provided, skipping Sentry initialization")

    logger.info(
        "Indexing spawned task starting: attempt=%s tenant=%s cc_pair=%s search_settings=%s",
        index_attempt_id,
        tenant_id,
        cc_pair_id,
        search_settings_id,
    )

    redis_connector = RedisConnector(tenant_id, cc_pair_id)

    if redis_connector.delete.fenced:
        raise SimpleJobException(
            f"Indexing will not start because connector deletion is in progress: "
            f"attempt={index_attempt_id} "
            f"cc_pair={cc_pair_id} "
            f"fence={redis_connector.delete.fence_key}",
            code=IndexingWatchdogTerminalStatus.BLOCKED_BY_DELETION.code,
        )

    if redis_connector.stop.fenced:
        raise SimpleJobException(
            f"Indexing will not start because a connector stop signal was detected: "
            f"attempt={index_attempt_id} "
            f"cc_pair={cc_pair_id} "
            f"fence={redis_connector.stop.fence_key}",
            code=IndexingWatchdogTerminalStatus.BLOCKED_BY_STOP_SIGNAL.code,
        )

    _verify_indexing_attempt(index_attempt_id, cc_pair_id, search_settings_id)

    try:
        with get_session_with_current_tenant() as db_session:
            attempt = get_index_attempt(db_session, index_attempt_id)
            if not attempt:
                raise SimpleJobException(
                    f"Index attempt not found: index_attempt={index_attempt_id}",
                    code=IndexingWatchdogTerminalStatus.INDEX_ATTEMPT_MISMATCH.code,
                )

            cc_pair = get_connector_credential_pair_from_id(
                db_session=db_session,
                cc_pair_id=cc_pair_id,
            )

            if not cc_pair:
                raise SimpleJobException(
                    f"cc_pair not found: cc_pair={cc_pair_id}",
                    code=IndexingWatchdogTerminalStatus.INDEX_ATTEMPT_MISMATCH.code,
                )

        callback = IndexingCallback(
            redis_connector,
        )

        logger.info(
            "Indexing spawned task running entrypoint: attempt=%s tenant=%s cc_pair=%s search_settings=%s",
            index_attempt_id,
            tenant_id,
            cc_pair_id,
            search_settings_id,
        )

        run_docfetching_entrypoint(
            app,
            index_attempt_id,
            tenant_id,
            cc_pair_id,
            is_ee,
            callback=callback,
        )

    except IndexAttemptAlreadyStartedError as e:
        # The attempt belongs to the delivery that started it: leave its status.
        raise SimpleJobException(
            str(e), code=IndexingWatchdogTerminalStatus.TASK_ALREADY_RUNNING.code
        ) from e

    except ConnectorValidationError as e:
        mark_attempt_failed_unless_terminal(index_attempt_id, e)
        raise SimpleJobException(
            f"Indexing task failed: attempt={index_attempt_id} "
            f"tenant={tenant_id} "
            f"cc_pair={cc_pair_id} "
            f"search_settings={search_settings_id}",
            code=IndexingWatchdogTerminalStatus.CONNECTOR_VALIDATION_ERROR.code,
        ) from e

    except Exception as e:
        logger.exception(
            "Indexing spawned task failed: attempt=%s tenant=%s cc_pair=%s search_settings=%s",
            index_attempt_id,
            tenant_id,
            cc_pair_id,
            search_settings_id,
        )
        mark_attempt_failed_unless_terminal(index_attempt_id, e)
        raise

    logger.info(
        "Indexing spawned task finished: attempt=%s cc_pair=%s search_settings=%s",
        index_attempt_id,
        cc_pair_id,
        search_settings_id,
    )
    # os._exit bypasses the drain and telemetry flush in _initializer's finally,
    # so do both here. The flush wait is bounded.
    reap_children_before_exit()
    stop_telemetry(flush_timeout=EXIT_FLUSH_SECONDS)
    os._exit(0)  # ensure process exits cleanly


def process_job_result(
    job: SimpleJob,
    connector_source: str | None,
    index_attempt_id: int,
    log_builder: ConnectorIndexingLogBuilder,
) -> SimpleJobResult:
    result = SimpleJobResult()
    result.connector_source = connector_source

    if job.process:
        result.exit_code = job.process.exitcode

    if job.status != "error":
        result.status = IndexingWatchdogTerminalStatus.SUCCEEDED
        return result

    ignore_exitcode = False

    # In EKS, there is an edge case where successful tasks return exit
    # code 1 in the cloud due to the set_spawn_method not sticking.
    # Workaround: check that the total number of batches is set, since this only
    # happens when docfetching completed successfully
    with get_session_with_current_tenant() as db_session:
        index_attempt = get_index_attempt(db_session, index_attempt_id)
        if index_attempt and index_attempt.total_batches is not None:
            ignore_exitcode = True
        stop_requested = index_attempt is not None and (
            index_attempt.cancellation_requested
            or index_attempt.connector_credential_pair.status
            in (
                ConnectorCredentialPairStatus.PAUSED,
                ConnectorCredentialPairStatus.DELETING,
            )
        )

    if ignore_exitcode:
        result.status = IndexingWatchdogTerminalStatus.SUCCEEDED
        task_logger.warning(
            log_builder.build(
                "Indexing watchdog - spawned task has non-zero exit code but completion signal is OK. Continuing...",
                exit_code=str(result.exit_code),
            )
        )
    else:
        if result.exit_code is not None:
            result.status = IndexingWatchdogTerminalStatus.from_code(result.exit_code)

        if result.status == IndexingWatchdogTerminalStatus.TASK_ALREADY_RUNNING:
            return result

        # A requested stop seen before the run started is not a failure.
        if (
            result.status == IndexingWatchdogTerminalStatus.BLOCKED_BY_STOP_SIGNAL
            and stop_requested
        ):
            return result

        # The connector did not fail, so the attempt must not count as a failure.
        if job.lost_fork_server():
            result.status = (
                IndexingWatchdogTerminalStatus.TERMINATED_BY_FORK_SERVER_LOSS
            )
            with get_session_with_current_tenant() as db_session:
                mark_attempt_interrupted(
                    index_attempt_id,
                    db_session,
                    "The indexing worker lost the process that runs its attempts. "
                    "The next run resumes from the last checkpoint.",
                )
            return result

        job_level_exception = job.exception()
        result.exception_str = f"Docfetching returned exit code {result.exit_code} with exception: {job_level_exception}"

    return result


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CONNECTOR_DOC_FETCHING_TASK,
    bind=True,
    acks_late=False,
    track_started=True,
)
def docfetching_proxy_task(
    self: Task,
    index_attempt_id: int,
    cc_pair_id: int,
    search_settings_id: int,
    tenant_id: str,
) -> None:
    """
    This task is the entrypoint for the full indexing pipeline, which is composed of two tasks:
    docfetching and docprocessing.
    This task is spawned by "try_creating_indexing_task" which is called in the "check_for_indexing" task.

    This task spawns a new process for a new scheduled index attempt. That
    new process (which runs the docfetching_task function) does the following:

    1)  determines parameters of the indexing attempt (which connector indexing function to run,
        start and end time, from prev checkpoint or not), then run that connector. Specifically,
        connectors are responsible for reading data from an outside source and converting it to Onyx documents.
        At the moment these two steps (reading external data and converting to an Onyx document)
        are not parallelized in most connectors; that's a subject for future work.

    Each document batch produced by step 1 is stored in the file store, and a docprocessing task is spawned
    to process it. docprocessing involves the steps listed below.

    2) upserts documents to postgres (index_doc_batch_prepare)
    3) chunks each document (optionally adds context for contextual rag)
    4) embeds chunks (embed_chunks_with_failure_handling) via a call to the model server
    5) write chunks to the document index (write_chunks_to_vector_db_with_backoff)
    6) update document and indexing metadata in postgres
    7) pulls all document IDs from the source and compares those IDs to locally stored documents and deletes
    all locally stored IDs missing from the most recently pulled document ID list

    Some important notes:
    Invariants:
    - docfetching proxy tasks are spawned by check_for_indexing. The proxy then runs the docfetching_task wrapped in a watchdog.
      The watchdog is responsible for monitoring the docfetching_task and marking the index attempt as failed
      if it is not making progress.
    - All docprocessing tasks are spawned by a docfetching task.
    - all docfetching tasks, docprocessing tasks, and document batches in the file store are
      associated with a specific index attempt.
    - the index attempt status is the source of truth for what is currently happening with the index attempt.
      It is coupled with the creation/running of docfetching and docprocessing tasks as much as possible.

    How we deal with failures/ partial indexing:
    - non-checkpointed connectors/ new runs in general => delete the old document batches from the file store and do the new run
    - checkpointed connectors + resuming from checkpoint => reissue the old document batches and do a new run

    Misc:
    - most inter-process communication is handled in postgres, some is still in redis and we're trying to remove it
    - Heartbeat spawned in docfetching and docprocessing is how check_for_indexing monitors liveliness
    - progress based liveliness check: if nothing is done in 3-6 hours, mark the attempt as failed
    - TODO: task level timeouts (i.e. a connector stuck in an infinite loop)


    Comments below are from the old version and some may no longer be valid.
    TODO(rkuo): refactor this so that there is a single return path where we canonically
    log the result of running this function.

    Some more Richard notes:
    celery out of process task execution strategy is pool=prefork, but it uses fork,
    and forking is inherently unstable.

    To work around this, we use pool=threads and proxy our work to a spawned task.

    acks_late must be set to False. Otherwise, celery's visibility timeout will
    cause any task that runs longer than the timeout to be redispatched by the broker.
    There appears to be no good workaround for this, so we need to handle redispatching
    manually.
    NOTE: we try/except all db access in this function because as a watchdog, this function
    needs to be extremely stable.
    """
    start = time.monotonic()

    result = SimpleJobResult()

    ctx = DocProcessingContext(
        tenant_id=tenant_id,
        cc_pair_id=cc_pair_id,
        search_settings_id=search_settings_id,
        index_attempt_id=index_attempt_id,
    )

    log_builder = ConnectorIndexingLogBuilder(ctx)

    task_logger.info(
        log_builder.build(
            "Indexing watchdog - starting",
            mp_start_method=str(multiprocessing.get_start_method()),
        )
    )

    if not self.request.id:
        task_logger.error("self.request.id is None!")

    if _is_duplicate_delivery(index_attempt_id):
        task_logger.warning(
            log_builder.build(
                "Indexing watchdog - duplicate delivery, attempt already started"
            )
        )
        return

    client = SimpleJobClient()
    task_logger.info("submitting docfetching_task with tenant_id=%s", tenant_id)

    job = client.submit(
        docfetching_task,
        self.app,
        index_attempt_id,
        cc_pair_id,
        search_settings_id,
        global_version.is_ee_version(),
        tenant_id,
    )

    if not job or not job.process:
        result.status = IndexingWatchdogTerminalStatus.SPAWN_FAILED
        task_logger.info(
            log_builder.build(
                "Indexing watchdog - finished",
                status=str(result.status.value),
                exit_code=str(result.exit_code),
            )
        )
        return

    # Ensure the process has moved out of the starting state
    num_waits = 0
    while True:
        if num_waits > 15:
            result.status = IndexingWatchdogTerminalStatus.SPAWN_NOT_ALIVE
            task_logger.info(
                log_builder.build(
                    "Indexing watchdog - finished",
                    status=str(result.status.value),
                    exit_code=str(result.exit_code),
                )
            )
            job.release()
            return

        if job.process.is_alive() or job.process.exitcode is not None:
            break

        sleep(1)
        num_waits += 1

    task_logger.info(
        log_builder.build(
            "Indexing watchdog - spawn succeeded",
            pid=str(job.process.pid),
        )
    )

    last_memory_emit_time = 0.0

    # Set when the memory limit trips; reused for the post-loop re-mark
    memory_limit_failure_reason: str | None = None

    try:
        with get_session_with_current_tenant() as db_session:
            index_attempt = get_index_attempt(
                db_session=db_session,
                index_attempt_id=index_attempt_id,
                eager_load_cc_pair=True,
            )
            if not index_attempt:
                raise RuntimeError("Index attempt not found")

            result.connector_source = (
                index_attempt.connector_credential_pair.connector.source.value
            )

            cc_pair = index_attempt.connector_credential_pair
            on_index_attempt_status_change(
                tenant_id=tenant_id,
                source=result.connector_source,
                cc_pair_id=cc_pair_id,
                connector_name=cc_pair.connector.name or f"cc_pair_{cc_pair_id}",
                status="in_progress",
            )

        while True:
            job.wait(timeout=WATCHDOG_POLL_SECONDS)

            # supervisord sends SIGTERM to the process group, so the subprocess can
            # end before this worker's handler sets the shutdown flag. Without the
            # wait, a deploy marks the attempt failed instead of interrupted.
            if job.status == "error":
                wait_for_worker_shutdown(SHUTDOWN_SIGNAL_GRACE_SECONDS)

            # Worker shutting down (SIGTERM). Mark the attempt INTERRUPTED before
            # terminating so the subprocess can't write a competing status, then
            # stop it. A fresh attempt resumes from checkpoint on the next beat.
            if is_worker_shutting_down():
                result.status = (
                    IndexingWatchdogTerminalStatus.TERMINATED_BY_WORKER_SHUTDOWN
                )
                try:
                    with get_session_with_current_tenant() as db_session:
                        attempt = get_index_attempt(db_session, index_attempt_id)
                        if attempt and not attempt.status.is_terminal():
                            mark_attempt_interrupted(
                                index_attempt_id,
                                db_session,
                                "Indexing worker shutting down (deploy or "
                                "autoscaling). The attempt resumes automatically "
                                "from the last checkpoint.",
                            )
                except Exception:
                    task_logger.exception(
                        log_builder.build(
                            "Indexing watchdog - transient exception marking index "
                            "attempt as interrupted on worker shutdown"
                        )
                    )
                try:
                    job.terminate_and_wait(
                        CELERY_INDEXING_WATCHDOG_SIGTERM_GRACE_SECONDS
                    )
                except Exception:
                    task_logger.exception(
                        log_builder.build(
                            "Indexing watchdog - exception while terminating "
                            "subprocess on worker shutdown"
                        )
                    )
                if job.process is not None:
                    result.exit_code = job.process.exitcode
                break

            # if the job is done, clean up and break
            if job.done():
                try:
                    result = process_job_result(
                        job, result.connector_source, index_attempt_id, log_builder
                    )
                except Exception:
                    task_logger.exception(
                        log_builder.build(
                            "Indexing watchdog - spawned task exceptioned"
                        )
                    )
                finally:
                    job.release()
                break

            pid = job.process.pid
            if pid is not None:
                # Only emit memory info once per minute (60 seconds)
                current_time = time.monotonic()
                if current_time - last_memory_emit_time >= 60.0:
                    emit_process_memory(
                        pid,
                        "indexing_worker",
                        {
                            "cc_pair_id": cc_pair_id,
                            "search_settings_id": search_settings_id,
                            "index_attempt_id": index_attempt_id,
                        },
                    )
                    last_memory_emit_time = current_time

                # Terminate the worker before it can trip the kernel OOM killer —
                # a kernel kill takes down the whole pod (the attempt heartbeat and
                # other tenants' tasks included) and surfaces as an opaque
                # "No heartbeat received" failure. Checked every loop iteration
                # since RSS can grow by GBs within the 60s emit cadence.
                if INDEXING_WORKER_MEMORY_LIMIT_MB > 0:
                    rss_mb: int | None = None
                    try:
                        rss_mb = psutil.Process(pid).memory_info().rss // (1024 * 1024)
                    except psutil.Error:
                        # process likely exited; job.done() handles it next loop
                        pass

                    if rss_mb is not None and rss_mb > INDEXING_WORKER_MEMORY_LIMIT_MB:
                        task_logger.warning(
                            log_builder.build(
                                "Indexing watchdog - memory limit exceeded; "
                                "terminating subprocess",
                                rss_mb=str(rss_mb),
                                limit_mb=str(INDEXING_WORKER_MEMORY_LIMIT_MB),
                                pid=str(pid),
                            )
                        )
                        result.status = (
                            IndexingWatchdogTerminalStatus.TERMINATED_BY_MEMORY_LIMIT
                        )
                        memory_limit_failure_reason = (
                            "Indexing worker exceeded the memory limit while "
                            f"fetching documents: rss_mb={rss_mb} "
                            f"limit_mb={INDEXING_WORKER_MEMORY_LIMIT_MB}. "
                            "This usually means the connector encountered "
                            "very large documents."
                        )

                        # mark failed before terminating so the subprocess's own
                        # termination handling can't write a competing status
                        try:
                            with get_session_with_current_tenant() as db_session:
                                mark_attempt_failed(
                                    index_attempt_id,
                                    db_session,
                                    memory_limit_failure_reason,
                                )
                        except Exception:
                            task_logger.exception(
                                log_builder.build(
                                    "Indexing watchdog - transient exception marking "
                                    "index attempt as failed after memory limit"
                                )
                            )

                        try:
                            job.terminate_and_wait(
                                CELERY_INDEXING_WATCHDOG_SIGTERM_GRACE_SECONDS
                            )
                        except Exception:
                            task_logger.exception(
                                log_builder.build(
                                    "Indexing watchdog - exception while terminating "
                                    "subprocess after memory limit exceeded"
                                )
                            )
                        if job.process is not None:
                            result.exit_code = job.process.exitcode
                        break

            # if the IndexAttempt row has been marked terminal (failed/canceled/
            # succeeded) by anyone else, the spawned subprocess is no longer doing
            # work that anyone cares about. Kill it so the worker thread is freed
            # up and a fresh attempt can be scheduled with a clean slate.
            try:
                with get_session_with_current_tenant() as db_session:
                    index_attempt = get_index_attempt(
                        db_session=db_session, index_attempt_id=index_attempt_id
                    )

                    if not index_attempt:
                        continue

                    if not index_attempt.is_finished():
                        continue

                    attempt_status = index_attempt.status
            except Exception:
                task_logger.exception(
                    log_builder.build(
                        "Indexing watchdog - transient exception looking up index attempt"
                    )
                )
                continue

            task_logger.warning(
                log_builder.build(
                    "Indexing watchdog - IndexAttempt reached terminal status while "
                    "subprocess was still running; terminating subprocess",
                    attempt_status=str(attempt_status.value),
                    pid=str(job.process.pid),
                )
            )
            result.status = (
                IndexingWatchdogTerminalStatus.TERMINATED_BY_ATTEMPT_FINALIZED
            )
            try:
                job.terminate_and_wait(CELERY_INDEXING_WATCHDOG_SIGTERM_GRACE_SECONDS)
            except Exception:
                task_logger.exception(
                    log_builder.build(
                        "Indexing watchdog - exception while terminating subprocess "
                        "after attempt finalization"
                    )
                )
            if job.process is not None:
                result.exit_code = job.process.exitcode
            break

    except Exception as e:
        result.status = IndexingWatchdogTerminalStatus.WATCHDOG_EXCEPTIONED
        if isinstance(e, ConnectorValidationError):
            # No need to expose full stack trace for validation errors
            result.exception_str = str(e)
        else:
            result.exception_str = traceback.format_exc()
        try:
            job.terminate_and_wait(CELERY_INDEXING_WATCHDOG_SIGTERM_GRACE_SECONDS)
        except Exception:
            task_logger.exception(
                log_builder.build(
                    "Indexing watchdog - exception while terminating subprocess "
                    "after a watchdog exception"
                )
            )

    elapsed = time.monotonic() - start
    if result.exception_str is not None:
        try:
            with get_session_with_current_tenant() as db_session:
                attempt = get_index_attempt(db_session, ctx.index_attempt_id)

                # only mark failures if not already terminal,
                # otherwise we're overwriting potential real stack traces
                if attempt and not attempt.status.is_terminal():
                    failure_reason = (
                        f"Spawned task exceptioned: exit_code={result.exit_code}"
                    )
                    mark_attempt_failed(
                        ctx.index_attempt_id,
                        db_session,
                        failure_reason=failure_reason,
                        full_exception_trace=result.exception_str,
                    )
        except Exception:
            task_logger.exception(
                log_builder.build(
                    "Indexing watchdog - transient exception marking index attempt as failed"
                )
            )

        normalized_exception_str = "None"
        if result.exception_str:
            normalized_exception_str = result.exception_str.replace(
                "\n", "\\n"
            ).replace('"', '\\"')

        task_logger.warning(
            log_builder.build(
                "Indexing watchdog - finished",
                source=result.connector_source,
                status=result.status.value,
                exit_code=str(result.exit_code),
                exception=f'"{normalized_exception_str}"',
                elapsed=f"{elapsed:.2f}s",
            )
        )
        raise RuntimeError(f"Exception encountered: traceback={result.exception_str}")

    # print without exception
    if result.status == IndexingWatchdogTerminalStatus.TERMINATED_BY_SIGNAL:
        try:
            with get_session_with_current_tenant() as db_session:
                logger.error(
                    "Marking attempt %s as canceled due to termination signal",
                    index_attempt_id,
                )
                mark_attempt_canceled(
                    index_attempt_id,
                    db_session,
                    "Connector termination signal detected",
                )
        except Exception:
            task_logger.exception(
                log_builder.build(
                    "Indexing watchdog - transient exception marking index attempt as canceled"
                )
            )

        job.terminate_and_wait(CELERY_INDEXING_WATCHDOG_SIGTERM_GRACE_SECONDS)
    elif result.status == IndexingWatchdogTerminalStatus.BLOCKED_BY_STOP_SIGNAL:
        # The docprocessing monitor may have canceled the attempt already.
        try:
            with get_session_with_current_tenant() as db_session:
                mark_attempt_canceled(
                    index_attempt_id,
                    db_session,
                    "Canceled before the run started: a cancel or stop was requested.",
                    unless_terminal=True,
                )
        except Exception:
            task_logger.exception(
                log_builder.build(
                    "Indexing watchdog - transient exception marking index attempt as canceled"
                )
            )
    elif result.status == IndexingWatchdogTerminalStatus.TERMINATED_BY_ACTIVITY_TIMEOUT:
        try:
            with get_session_with_current_tenant() as db_session:
                mark_attempt_failed(
                    index_attempt_id,
                    db_session,
                    "Indexing watchdog - activity timeout exceeded: "
                    f"attempt={index_attempt_id} "
                    f"timeout={CELERY_INDEXING_WATCHDOG_CONNECTOR_TIMEOUT}s",
                )
        except Exception:
            logger.exception(
                log_builder.build(
                    "Indexing watchdog - transient exception marking index attempt as failed"
                )
            )
        job.terminate_and_wait(CELERY_INDEXING_WATCHDOG_SIGTERM_GRACE_SECONDS)
    elif (
        result.status == IndexingWatchdogTerminalStatus.TERMINATED_BY_ATTEMPT_FINALIZED
    ):
        # the IndexAttempt row was already marked terminal by whoever finalized it
        # (e.g. heartbeat watchdog marking it FAILED, user requesting cancellation,
        # successful completion in the spawned process before we noticed). The
        # subprocess has been killed in the watchdog loop above; no further DB
        # writes are needed here.
        pass
    elif result.status == IndexingWatchdogTerminalStatus.TERMINATED_BY_WORKER_SHUTDOWN:
        # already marked INTERRUPTED in the loop (best-effort). The heartbeat
        # watchdog is the fallback if that write failed, so nothing to do here.
        pass
    elif result.status == IndexingWatchdogTerminalStatus.TERMINATED_BY_MEMORY_LIMIT:
        # subprocess already terminated in the watchdog loop. Re-mark in case the
        # in-loop mark_attempt_failed hit a transient DB error — otherwise the
        # attempt lingers in_progress until the heartbeat watchdog fails it with
        # the opaque "No heartbeat received" message this status exists to replace.
        try:
            with get_session_with_current_tenant() as db_session:
                attempt = get_index_attempt(db_session, index_attempt_id)
                if attempt and not attempt.status.is_terminal():
                    mark_attempt_failed(
                        index_attempt_id,
                        db_session,
                        memory_limit_failure_reason
                        or "Indexing worker exceeded the memory limit",
                    )
        except Exception:
            task_logger.exception(
                log_builder.build(
                    "Indexing watchdog - transient exception marking index attempt "
                    "as failed after memory limit"
                )
            )
    else:
        pass

    task_logger.info(
        log_builder.build(
            "Indexing watchdog - finished",
            source=result.connector_source,
            status=str(result.status.value),
            exit_code=str(result.exit_code),
            elapsed=f"{elapsed:.2f}s",
        )
    )
