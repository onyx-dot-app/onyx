"""Delete one playground tenant's data, queued by `POST /tenants/data-delete`.

The control plane calls the route every hour until nothing is left, so a run
that stops early or fails is queued again by the next call.
"""

from celery import shared_task

from ee.onyx.server.tenants.tenant_delete import (
    clear_delete_queued,
    delete_tenant_data,
)
from onyx.background.celery.apps.app_base import task_logger
from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import ONYX_CLOUD_TENANT_ID, OnyxCeleryTask, OnyxRedisLocks

# Longer than a run: the OpenSearch budget, the wait for the schema drop lock,
# the drop itself, and the S3 and cache steps.
_TASK_LOCK_TTL_S = 20 * 60


@shared_task(
    name=OnyxCeleryTask.DELETE_TENANT_DATA,
    ignore_result=True,
)
def delete_tenant_data_task(*, tenant_id: str) -> None:
    execute_tenant_data_delete(tenant_id)


def execute_tenant_data_delete(tenant_id: str) -> None:
    """Run one delete for the tenant, unless another run holds its lock."""
    task_lock = get_cache_backend(tenant_id=ONYX_CLOUD_TENANT_ID).lock(
        f"{OnyxRedisLocks.TENANT_DELETE_LOCK_PREFIX}:{tenant_id}",
        timeout=_TASK_LOCK_TTL_S,
    )
    if not task_lock.acquire(blocking=False):
        task_logger.info("Tenant data delete %s: another run is active", tenant_id)
        return
    try:
        delete_tenant_data(tenant_id)
    finally:
        # Released before the marker is cleared, so a task queued right after
        # finds the lock free.
        if task_lock.owned():
            task_lock.release()
        clear_delete_queued(tenant_id)
