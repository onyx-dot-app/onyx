"""Run a periodic check when the work that it waits for ends, not at its next beat.

`request_check` keeps one waiting request for each check, so a burst of edits or of
finished tasks sends one check. The check clears the request before it reads any state,
so it sees everything that happened before the request. Beat still sends each check, and
that covers a request that is lost.
"""

from celery import Celery

from onyx.background.celery.tasks.beat_schedule import BEAT_EXPIRES_DEFAULT
from onyx.configs.constants import OnyxCeleryPriority, OnyxCeleryTask
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.indexing_coordination import IndexingCoordination
from onyx.redis.redis_pool import get_redis_client
from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()


def _request_key(check_name: str) -> str:
    return f"check_requested:{check_name}"


def _beat_skips_tenant(check_name: str, tenant_id: str) -> bool:
    """The rules of the cloud beat: nothing new starts for a tenant whose data is being
    deleted, and only connector deletion runs for a gated or read-only tenant."""
    if not MULTI_TENANT:
        return False
    if (
        tenant_id
        in fetch_ee_implementation_or_noop(
            "onyx.server.tenants.deleting_tenants", "get_deleting_tenants", set()
        )()
    ):
        return True
    return check_name != OnyxCeleryTask.CHECK_FOR_CONNECTOR_DELETION and any(
        fetch_ee_implementation_or_noop(
            "onyx.server.tenants.product_gating", rule, False
        )(tenant_id)
        for rule in ("is_tenant_gated", "is_tenant_read_only")
    )


def request_check(celery_app: Celery, check_name: str, tenant_id: str) -> None:
    """Send the check now, unless a request for it already waits. Does not raise: the
    caller's work is done, and beat sends the check anyway."""
    try:
        if _beat_skips_tenant(check_name, tenant_id):
            return
        # The key lives as long as the task, and longer than any check runs.
        if not get_redis_client(tenant_id=tenant_id).set(
            _request_key(check_name), 1, nx=True, ex=BEAT_EXPIRES_DEFAULT
        ):
            return
        try:
            celery_app.send_task(
                check_name,
                kwargs={"tenant_id": tenant_id},
                priority=OnyxCeleryPriority.HIGH,
                expires=BEAT_EXPIRES_DEFAULT,
            )
        except Exception:
            clear_check_request(check_name, tenant_id)
            raise
    except Exception:
        logger.exception("Could not request %s; beat sends it later", check_name)


def clear_check_request(check_name: str, tenant_id: str) -> bool:
    """Called by the check when it holds its lock, before it reads any state. Returns
    whether a request waited."""
    return bool(get_redis_client(tenant_id=tenant_id).delete(_request_key(check_name)))


def repeat_check_if_requested(
    celery_app: Celery, check_name: str, tenant_id: str
) -> None:
    """Called by the check after it releases its lock. A request that came during the
    check found the lock taken and did nothing."""
    if clear_check_request(check_name, tenant_id):
        request_check(celery_app, check_name, tenant_id)


def request_indexing_check_if_all_batches_done(
    celery_app: Celery, index_attempt_id: int, tenant_id: str
) -> None:
    """Call it after a batch is counted and after the listing sets the total, because
    either one can come last. Only the check ends the run."""
    try:
        with get_session_with_current_tenant() as db_session:
            done = IndexingCoordination.all_batches_completed(
                db_session, index_attempt_id
            )
    except Exception:
        logger.exception("Could not read the batches of attempt %s", index_attempt_id)
        return
    if done:
        request_check(celery_app, OnyxCeleryTask.CHECK_FOR_INDEXING, tenant_id)
