from uuid import UUID

from celery import Task, shared_task

from onyx.configs.constants import OnyxCeleryTask
from onyx.skills.marketplace.sync import (
    SYNC_MAX_SECONDS,
    enqueue_due_marketplace_syncs,
    run_marketplace_sync,
)


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.SYNC_MARKETPLACE,
    soft_time_limit=SYNC_MAX_SECONDS,
    bind=True,
    ignore_result=True,
)
def sync_marketplace_task(
    self: Task,  # noqa: ARG001
    *,
    marketplace_id: str,
    tenant_id: str,  # noqa: ARG001
    full: bool,
) -> None:
    run_marketplace_sync(UUID(marketplace_id), full)


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.SYNC_DUE_MARKETPLACES,
    ignore_result=True,
    bind=True,
)
def sync_due_marketplaces_task(self: Task, *, tenant_id: str) -> int:  # noqa: ARG001
    """Queue a sync of each GitHub marketplace whose last sync is a day old."""
    return enqueue_due_marketplace_syncs(tenant_id)
