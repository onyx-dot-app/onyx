"""Periodic poller for NO_VECTOR_DB deployments.

Replaces Celery Beat and background workers with a lightweight daemon thread
that runs from the API server process.  Two responsibilities:

1. Recovery polling (every 30 s): re-processes user files stuck in
   PROCESSING / DELETING / needs_sync states via the drain loops defined
   in ``task_utils.py``.

2. Periodic task execution (configurable intervals): runs LLM model updates
   and scheduled evals at their configured cadences, with Postgres advisory
   lock deduplication across multiple API server instances.
"""

import contextvars
import threading
import time
from collections.abc import Callable

from pydantic import BaseModel, ConfigDict

from onyx.utils.logger import setup_logger

logger = setup_logger()

RECOVERY_INTERVAL_SECONDS = 30
PERIODIC_TASK_LOCK_BASE = 20_000
PERIODIC_TASK_KV_PREFIX = "periodic_poller:last_claimed:"


_NEVER_RAN: float = -1e18


class _PeriodicTaskDef(BaseModel):
    model_config = ConfigDict(strict=True)

    name: str
    interval_seconds: float
    lock_id: int
    run_fn: Callable[[], None]
    last_run_at: float = _NEVER_RAN


def _run_auto_llm_update() -> None:
    from onyx.configs.app_configs import AUTO_LLM_CONFIG_URL

    if not AUTO_LLM_CONFIG_URL:
        return

    from onyx.llm.well_known_providers.auto_update_service import (
        sync_auto_update_providers,
    )

    sync_auto_update_providers()


def _run_cache_cleanup() -> None:
    from onyx.cache.postgres_backend import cleanup_expired_cache_entries

    cleanup_expired_cache_entries()


def _run_license_reclaim() -> None:
    from onyx.utils.variable_functionality import fetch_versioned_implementation
    from shared_configs.contextvars import get_current_tenant_id

    fetch_versioned_implementation(
        "onyx.background.celery.tasks.license_reclaim.tasks",
        "reclaim_license_task",
    )(tenant_id=get_current_tenant_id())


def _run_scheduled_eval() -> None:
    from onyx.configs.app_configs import (
        BRAINTRUST_API_KEY,
        SCHEDULED_EVAL_DATASET_NAMES,
        SCHEDULED_EVAL_PERMISSIONS_EMAIL,
        SCHEDULED_EVAL_PROJECT,
    )

    if not all(
        [
            BRAINTRUST_API_KEY,
            SCHEDULED_EVAL_PROJECT,
            SCHEDULED_EVAL_DATASET_NAMES,
            SCHEDULED_EVAL_PERMISSIONS_EMAIL,
        ]
    ):
        return

    from datetime import datetime, timezone

    from onyx.evals.eval import run_eval
    from onyx.evals.models import EvalConfigurationOptions

    run_timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for dataset_name in SCHEDULED_EVAL_DATASET_NAMES:
        try:
            run_eval(
                configuration=EvalConfigurationOptions(
                    search_permissions_email=SCHEDULED_EVAL_PERMISSIONS_EMAIL,
                    dataset_name=dataset_name,
                    no_send_logs=False,
                    braintrust_project=SCHEDULED_EVAL_PROJECT,
                    experiment_name=f"{dataset_name} - {run_timestamp}",
                ),
                remote_dataset_name=dataset_name,
            )
        except Exception:
            logger.exception(
                "Periodic poller - Failed scheduled eval for dataset %s", dataset_name
            )


def _run_oauth_provider_cleanup() -> None:
    from onyx.background.celery.tasks.oauth_provider.tasks import (
        cleanup_oauth_provider_clients,
        cleanup_oauth_provider_grants,
    )
    from shared_configs.contextvars import get_current_tenant_id

    cleanup_oauth_provider_grants.run(tenant_id=get_current_tenant_id())
    cleanup_oauth_provider_clients.run()


# The thread of each long job by name, so the next start waits for it to end.
_BACKGROUND_THREADS: dict[str, threading.Thread] = {}


def _start_on_own_thread(name: str, target: Callable[[str], None]) -> None:
    """Run `target(tenant_id)` on its own thread, unless the last start of
    `name` still runs: the recovery loop must keep running meanwhile."""
    from shared_configs.contextvars import get_current_tenant_id

    running = _BACKGROUND_THREADS.get(name)
    if running is not None and running.is_alive():
        return
    thread = threading.Thread(
        target=contextvars.copy_context().run,
        args=(target, get_current_tenant_id()),
        name=name,
        daemon=True,
    )
    _BACKGROUND_THREADS[name] = thread
    thread.start()


def _run_memory_dreaming() -> None:
    """The day's dreams make one model call for each user."""
    from onyx.background.celery.tasks.memory_dreaming.tasks import (
        run_memory_dreaming_inline,
    )

    _start_on_own_thread("memory-dreaming", run_memory_dreaming_inline)


def _clean_up_sandbox_archives(tenant_id: str) -> None:
    from onyx.background.celery.tasks.sandbox.tasks import (
        clean_up_sandbox_archives_task,
    )

    clean_up_sandbox_archives_task.run(tenant_id=tenant_id)  # ty: ignore[invalid-argument-type]


def _run_sandbox_archive_cleanup() -> None:
    """Session archive deletes and the browser profile expiry. A run can
    take ARCHIVE_CLEANUP_DEADLINE_SECONDS."""
    _start_on_own_thread("sandbox-archive-cleanup", _clean_up_sandbox_archives)


def _run_fleet_telemetry() -> None:
    from onyx.utils.fleet_telemetry_collector import collect_snapshots
    from shared_configs.contextvars import get_current_tenant_id

    collect_snapshots(get_current_tenant_id())


_CACHE_CLEANUP_INTERVAL_SECONDS = 300
_OAUTH_PROVIDER_CLEANUP_INTERVAL_SECONDS = 24 * 3600
# Hourly, as on Celery: a cache key lets one run a day dream, and a run that
# failed to pick its users releases the key so the next hour retries.
_MEMORY_DREAMING_INTERVAL_SECONDS = 3600
# The beat interval of the same task on Celery.
_SANDBOX_ARCHIVE_CLEANUP_INTERVAL_SECONDS = 15 * 60
# The lead-up reclaim rate. No beat runs here, so this thread sets the cadence.
_LICENSE_RECLAIM_INTERVAL_SECONDS = 6 * 3600


def _build_periodic_tasks() -> list[_PeriodicTaskDef]:
    from onyx.configs.app_configs import (
        AUTO_LLM_CONFIG_URL,
        CACHE_BACKEND,
        DISABLE_TELEMETRY,
        SCHEDULED_EVAL_DATASET_NAMES,
    )
    from onyx.configs.constants import CacheBackendType
    from onyx.utils.fleet_telemetry import COLLECTION_INTERVAL_SECONDS
    from onyx.utils.variable_functionality import global_version
    from shared_configs.configs import AUTO_LLM_UPDATE_INTERVAL_SECONDS

    tasks: list[_PeriodicTaskDef] = []
    if CACHE_BACKEND == CacheBackendType.POSTGRES:
        tasks.append(
            _PeriodicTaskDef(
                name="cache-cleanup",
                interval_seconds=_CACHE_CLEANUP_INTERVAL_SECONDS,
                lock_id=PERIODIC_TASK_LOCK_BASE + 2,
                run_fn=_run_cache_cleanup,
            )
        )
    if AUTO_LLM_CONFIG_URL:
        tasks.append(
            _PeriodicTaskDef(
                name="auto-llm-update",
                interval_seconds=AUTO_LLM_UPDATE_INTERVAL_SECONDS,
                lock_id=PERIODIC_TASK_LOCK_BASE,
                run_fn=_run_auto_llm_update,
            )
        )
    if SCHEDULED_EVAL_DATASET_NAMES:
        tasks.append(
            _PeriodicTaskDef(
                name="scheduled-eval",
                interval_seconds=7 * 24 * 3600,
                lock_id=PERIODIC_TASK_LOCK_BASE + 1,
                run_fn=_run_scheduled_eval,
            )
        )
    # EE-only: no license exists elsewhere. This deployment runs no Celery
    # worker, so neither beat nor the point-of-use scheduler can renew.
    if global_version.is_ee_version():
        tasks.append(
            _PeriodicTaskDef(
                name="license-reclaim",
                interval_seconds=_LICENSE_RECLAIM_INTERVAL_SECONDS,
                lock_id=PERIODIC_TASK_LOCK_BASE + 3,
                run_fn=_run_license_reclaim,
            )
        )
    tasks.append(
        _PeriodicTaskDef(
            name="oauth-provider-cleanup",
            interval_seconds=_OAUTH_PROVIDER_CLEANUP_INTERVAL_SECONDS,
            lock_id=PERIODIC_TASK_LOCK_BASE + 4,
            run_fn=_run_oauth_provider_cleanup,
        )
    )
    tasks.append(
        _PeriodicTaskDef(
            name="memory-dreaming",
            interval_seconds=_MEMORY_DREAMING_INTERVAL_SECONDS,
            lock_id=PERIODIC_TASK_LOCK_BASE + 6,
            run_fn=_run_memory_dreaming,
        )
    )
    # Lite can run Firecracker sandboxes, and no Celery beat runs there to
    # delete their archives and expire their browser profiles.
    tasks.append(
        _PeriodicTaskDef(
            name="sandbox-archive-cleanup",
            interval_seconds=_SANDBOX_ARCHIVE_CLEANUP_INTERVAL_SECONDS,
            lock_id=PERIODIC_TASK_LOCK_BASE + 7,
            run_fn=_run_sandbox_archive_cleanup,
        )
    )
    if not DISABLE_TELEMETRY:
        tasks.append(
            _PeriodicTaskDef(
                name="fleet-telemetry",
                interval_seconds=COLLECTION_INTERVAL_SECONDS,
                lock_id=PERIODIC_TASK_LOCK_BASE + 5,
                run_fn=_run_fleet_telemetry,
            )
        )
    return tasks


def _try_claim_task(task_def: _PeriodicTaskDef) -> bool:
    """Atomically check whether *task_def* should run and record a claim.

    Uses a transaction-scoped advisory lock for atomicity combined with a
    ``KVStore`` timestamp for cross-instance dedup.  The DB session is held
    only for this brief claim transaction, not during task execution.
    """
    from datetime import datetime, timezone

    from sqlalchemy import text

    from onyx.db.engine.sql_engine import get_session_with_current_tenant
    from onyx.db.kv_store import add_kv_store_row__no_commit, fetch_kv_store_row

    kv_key = PERIODIC_TASK_KV_PREFIX + task_def.name

    with get_session_with_current_tenant() as db_session:
        # db-ops-outside-db: allow advisory lock, not a table query
        acquired = db_session.execute(
            text("SELECT pg_try_advisory_xact_lock(:id)"),
            {"id": task_def.lock_id},
        ).scalar()
        if not acquired:
            return False

        row = fetch_kv_store_row(db_session, kv_key)
        if row and row.value is not None:
            last_claimed = datetime.fromisoformat(str(row.value))
            elapsed = (datetime.now(timezone.utc) - last_claimed).total_seconds()
            if elapsed < task_def.interval_seconds:
                return False

        now_ts = datetime.now(timezone.utc).isoformat()
        if row:
            row.value = now_ts
        else:
            add_kv_store_row__no_commit(db_session, kv_key, now_ts)
        db_session.commit()

    return True


def _try_run_periodic_task(task_def: _PeriodicTaskDef) -> None:
    """Run *task_def* if its interval has elapsed and no peer holds the lock."""
    now = time.monotonic()
    if now - task_def.last_run_at < task_def.interval_seconds:
        return

    if not _try_claim_task(task_def):
        return

    try:
        task_def.run_fn()
        task_def.last_run_at = now
    except Exception:
        logger.exception(
            "Periodic poller - Error running periodic task %s", task_def.name
        )


def _run_drain_loops(tenant_id: str) -> None:
    from onyx.background.task_utils import (
        drain_delete_loop,
        drain_processing_loop,
        drain_project_sync_loop,
    )

    drain_processing_loop(tenant_id)
    drain_delete_loop(tenant_id)
    drain_project_sync_loop(tenant_id)


def recover_stuck_user_files(tenant_id: str) -> None:
    """Run all drain loops once to re-process files left in intermediate states.

    Called from ``lifespan()`` on startup when ``DISABLE_VECTOR_DB`` is set.
    """
    logger.info("recover_stuck_user_files - Checking for stuck user files")
    try:
        _run_drain_loops(tenant_id)
    except Exception:
        logger.exception("recover_stuck_user_files - Error during recovery")


_shutdown_event = threading.Event()
_poller_thread: threading.Thread | None = None


def _poller_loop(tenant_id: str) -> None:
    from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

    CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)

    periodic_tasks = _build_periodic_tasks()
    logger.info(
        "Periodic poller started with %s periodic task(s): %s",
        len(periodic_tasks),
        [t.name for t in periodic_tasks],
    )

    while not _shutdown_event.is_set():
        try:
            _run_drain_loops(tenant_id)
        except Exception:
            logger.exception("Periodic poller - Error in recovery polling")

        for task_def in periodic_tasks:
            try:
                _try_run_periodic_task(task_def)
            except Exception:
                logger.exception(
                    "Periodic poller - Unhandled error checking task %s", task_def.name
                )

        _shutdown_event.wait(RECOVERY_INTERVAL_SECONDS)


def start_periodic_poller(tenant_id: str) -> None:
    """Start the periodic poller daemon thread."""
    global _poller_thread  # noqa: PLW0603
    _shutdown_event.clear()
    _poller_thread = threading.Thread(
        target=_poller_loop,
        args=(tenant_id,),
        daemon=True,
        name="no-vectordb-periodic-poller",
    )
    _poller_thread.start()
    logger.info("Periodic poller thread started")


def stop_periodic_poller() -> None:
    """Signal the periodic poller to stop and wait for it to exit."""
    global _poller_thread  # noqa: PLW0603
    if _poller_thread is None:
        return
    _shutdown_event.set()
    _poller_thread.join(timeout=10)
    if _poller_thread.is_alive():
        logger.warning("Periodic poller thread did not stop within timeout")
    _poller_thread = None
    logger.info("Periodic poller thread stopped")
