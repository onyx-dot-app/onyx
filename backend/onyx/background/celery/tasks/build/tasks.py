"""Celery tasks for chat sandbox session saves."""

import time
from uuid import UUID

from celery import Task, shared_task

from onyx.background.celery.apps.app_base import task_logger
from onyx.configs.constants import OnyxCeleryPriority, OnyxCeleryQueues, OnyxCeleryTask
from onyx.server.features.build.configs import CONTAINER_HARNESS_ENABLED
from onyx.server.features.build.sandbox.firecracker.purge import (
    purge_expired_harness_sessions,
)
from onyx.server.features.build.sandbox.harness_factory import (
    get_container_harness_sandbox,
)
from onyx.server.features.build.timeouts import (
    SANDBOX_CLEANUP_DEADLINE_SECONDS as TIMEOUT_SECONDS,
)
from onyx.server.settings.store import load_settings

# Saves purged per retention run; the hourly chain end takes the rest.
HARNESS_RETENTION_PURGE_BATCH_SIZE = 100
# An idle stop that waits longer than this in the queue is dropped.
HARNESS_IDLE_STOP_EXPIRES_SECONDS = 5 * 60


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.PURGE_EXPIRED_HARNESS_SESSIONS,
    soft_time_limit=TIMEOUT_SECONDS,
    bind=True,
    ignore_result=True,
)
def purge_expired_harness_sessions_task(
    self: Task,  # noqa: ARG001
    *,
    tenant_id: str,  # noqa: ARG001
) -> None:
    """Firecracker session saves that chat retention no longer keeps. Sent
    by the EE chat retention chain; uses the window set now."""
    retention_days = load_settings().maximum_chat_retention_days
    if retention_days is None:
        return
    purge_expired_harness_sessions(
        retention_days,
        HARNESS_RETENTION_PURGE_BATCH_SIZE,
        time.monotonic() + TIMEOUT_SECONDS,
    )


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.SWEEP_HARNESS_CONTAINERS,
    soft_time_limit=TIMEOUT_SECONDS,
    bind=True,
    ignore_result=True,
)
def sweep_harness_containers_task(
    self: Task,
    *,
    tenant_id: str | None = None,  # noqa: ARG001
) -> None:
    """Delete harness sandbox containers that no record names, and send an
    idle stop for each idle one. Cluster-wide: one runtime listing covers
    every tenant."""
    if not CONTAINER_HARNESS_ENABLED:
        return
    sandbox = get_container_harness_sandbox()
    for key in sandbox.sweep(time.monotonic() + TIMEOUT_SECONDS):
        self.app.send_task(
            OnyxCeleryTask.STOP_IDLE_HARNESS_CONTAINER,
            kwargs={"tenant_id": key.tenant_id, "sandbox_id": str(key.sandbox_id)},
            queue=OnyxCeleryQueues.SANDBOX,
            priority=OnyxCeleryPriority.LOW,
            # The next sweep sends it again.
            expires=HARNESS_IDLE_STOP_EXPIRES_SECONDS,
        )


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.STOP_IDLE_HARNESS_CONTAINER,
    soft_time_limit=TIMEOUT_SECONDS,
    bind=True,
    ignore_result=True,
)
def stop_idle_harness_container_task(
    self: Task,  # noqa: ARG001
    *,
    tenant_id: str,
    sandbox_id: str,
) -> None:
    """Save the sessions of one idle harness sandbox container, then delete
    it, while it stays idle."""
    if not CONTAINER_HARNESS_ENABLED:
        return
    outcome = get_container_harness_sandbox().stop_if_idle(tenant_id, UUID(sandbox_id))
    task_logger.info("Harness sandbox %s idle stop: %s", sandbox_id, outcome.value)
