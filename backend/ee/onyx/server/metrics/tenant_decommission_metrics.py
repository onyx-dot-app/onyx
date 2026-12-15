"""Prometheus counters for automatic Cloud tenant decommission.

Not labeled by tenant_id, which has no bound.
"""

from prometheus_client import Counter

from onyx.utils.logger import setup_logger

logger = setup_logger()

TENANT_DECOMMISSION_REQUESTED = Counter(
    "onyx_tenant_decommission_requested_total",
    "Decommission requests from the control plane",
    ["dry_run"],
)

TENANT_DECOMMISSION_REFUSED = Counter(
    "onyx_tenant_decommission_refused_total",
    "Decommission requests or task runs refused by the eligibility check",
    ["stage", "reason"],
)

TENANT_DECOMMISSION_COMPLETED = Counter(
    "onyx_tenant_decommission_completed_total",
    "Tenants whose data plane records and control plane rows were deleted",
)

TENANT_DECOMMISSION_FAILED = Counter(
    "onyx_tenant_decommission_failed_total",
    "Decommission task runs that stopped with an error",
    ["reason"],
)


def inc_decommission_requested(dry_run: bool) -> None:
    try:
        TENANT_DECOMMISSION_REQUESTED.labels(dry_run=str(dry_run).lower()).inc()
    except Exception:
        logger.debug("Failed to record decommission requested", exc_info=True)


def inc_decommission_refused(stage: str, reason: str) -> None:
    try:
        TENANT_DECOMMISSION_REFUSED.labels(stage=stage, reason=reason).inc()
    except Exception:
        logger.debug("Failed to record decommission refused", exc_info=True)


def inc_decommission_completed() -> None:
    try:
        TENANT_DECOMMISSION_COMPLETED.inc()
    except Exception:
        logger.debug("Failed to record decommission completed", exc_info=True)


def inc_decommission_failed(reason: str) -> None:
    try:
        TENANT_DECOMMISSION_FAILED.labels(reason=reason).inc()
    except Exception:
        logger.debug("Failed to record decommission failed", exc_info=True)
