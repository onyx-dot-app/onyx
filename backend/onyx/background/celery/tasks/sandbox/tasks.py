"""Celery tasks for chat sandbox session saves and Firecracker node demand."""

import time
from functools import lru_cache
from uuid import UUID

from celery import Task, shared_task
from kubernetes import client

from onyx.background.celery.apps.app_base import task_logger
from onyx.cache.factory import get_shared_cache_backend
from onyx.configs.constants import OnyxCeleryPriority, OnyxCeleryQueues, OnyxCeleryTask
from onyx.configs.sandbox_configs import (
    CONTAINER_HARNESS_ENABLED,
    SANDBOX_BROWSER_PROFILE_TTL_DAYS,
)
from onyx.configs.sandbox_configs import (
    SANDBOX_CLEANUP_DEADLINE_SECONDS as TIMEOUT_SECONDS,
)
from onyx.microvm.configs import (
    SANDBOX_FC_NODE_DEMAND_DEPLOYMENT,
    SANDBOX_FC_NODE_DEMAND_ENABLED,
    SANDBOX_FC_NODE_DEMAND_HEADROOM_VMS,
    SANDBOX_FC_NODE_DEMAND_MAX_NODES,
    SANDBOX_FC_NODE_DEMAND_MIN_NODES,
    SANDBOX_FC_NODE_DEMAND_NAMESPACE,
    SANDBOX_FC_NODE_DEMAND_VMS_PER_NODE,
)
from onyx.microvm.node_demand import scale_node_demand
from onyx.server.features.sandbox.firecracker.archive_cleanup import (
    delete_due_archives,
)
from onyx.server.features.sandbox.firecracker.purge import (
    purge_expired_browser_profiles,
    purge_expired_harness_sessions,
)
from onyx.server.features.sandbox.harness_factory import (
    get_container_harness_sandbox,
)
from onyx.server.features.sandbox.kubernetes.k8s_client import (
    build_runtime_api_client,
    load_kube_config,
)
from onyx.server.metrics.sandbox_node_demand_metrics import observe_node_demand
from onyx.server.settings.store import load_settings

# Saves purged per retention run; the hourly chain end takes the rest.
HARNESS_RETENTION_PURGE_BATCH_SIZE = 100
# An idle stop that waits longer than this in the queue is dropped.
HARNESS_IDLE_STOP_EXPIRES_SECONDS = 5 * 60
# Under the 15 minute beat interval of the archive cleanup.
ARCHIVE_CLEANUP_DEADLINE_SECONDS = 10 * 60
# The archive deletes stop at this point, so the browser profile expiry
# always gets the rest of the run.
ARCHIVE_DELETE_DEADLINE_SECONDS = ARCHIVE_CLEANUP_DEADLINE_SECONDS // 2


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
    by the EE chat retention chain; does nothing while retention is off."""
    if load_settings().maximum_chat_retention_days is None:
        return
    purge_expired_harness_sessions(
        HARNESS_RETENTION_PURGE_BATCH_SIZE,
        time.monotonic() + TIMEOUT_SECONDS,
    )


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.CLEAN_UP_SANDBOX_ARCHIVES,
    soft_time_limit=ARCHIVE_CLEANUP_DEADLINE_SECONDS,
    bind=True,
    ignore_result=True,
)
def clean_up_sandbox_archives_task(
    self: Task,  # noqa: ARG001
    *,
    tenant_id: str,  # noqa: ARG001
) -> None:
    """Delete the session archives whose cleanup rows are due, then clear
    the browser profiles past their TTL. On the `sandbox` queue: a profile
    clear on a running VM needs the host agent client certificates."""
    start = time.monotonic()
    delete_due_archives(start + ARCHIVE_DELETE_DEADLINE_SECONDS)
    purge_expired_browser_profiles(
        SANDBOX_BROWSER_PROFILE_TTL_DAYS, start + ARCHIVE_CLEANUP_DEADLINE_SECONDS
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


@lru_cache(maxsize=1)
def _node_demand_kube_apis() -> tuple[client.AppsV1Api, client.CoreV1Api]:
    """Built once per process; a failed build raises and is tried again."""
    load_kube_config()
    api_client = build_runtime_api_client()
    return client.AppsV1Api(api_client), client.CoreV1Api(api_client)


@shared_task(  # ty: ignore[invalid-argument-type]
    name=OnyxCeleryTask.SCALE_SANDBOX_FC_NODE_DEMAND,
    bind=True,
    ignore_result=True,
)
def scale_sandbox_fc_node_demand_task(
    self: Task,  # noqa: ARG001
    *,
    tenant_id: str | None = None,  # noqa: ARG001
) -> None:
    """Set the KVM node demand Deployment replicas from the node reports.
    Cluster-wide. A cache or Kubernetes API error skips this pass; the next
    beat tries again."""
    if not SANDBOX_FC_NODE_DEMAND_ENABLED:
        return
    if not SANDBOX_FC_NODE_DEMAND_DEPLOYMENT:
        task_logger.error(
            "SANDBOX_FC_NODE_DEMAND_ENABLED is set without "
            "SANDBOX_FC_NODE_DEMAND_DEPLOYMENT; node demand does nothing"
        )
        return
    try:
        apps_api, core_api = _node_demand_kube_apis()
        demand = scale_node_demand(
            get_shared_cache_backend(),
            apps_api,
            core_api,
            namespace=SANDBOX_FC_NODE_DEMAND_NAMESPACE,
            deployment=SANDBOX_FC_NODE_DEMAND_DEPLOYMENT,
            headroom_vms=SANDBOX_FC_NODE_DEMAND_HEADROOM_VMS,
            min_nodes=SANDBOX_FC_NODE_DEMAND_MIN_NODES,
            max_nodes=SANDBOX_FC_NODE_DEMAND_MAX_NODES,
            fallback_vms_per_node=SANDBOX_FC_NODE_DEMAND_VMS_PER_NODE,
            now=int(time.time()),
        )
    except Exception:
        task_logger.exception("sandbox_fc_node_demand_failed")
        return
    if demand is not None:
        observe_node_demand(demand)
