"""Per-tenant metering of harness sandbox run time
(`UsageType.SANDBOX_SECONDS`). Records only; no limit reads it yet.

Metering follows the passes that already see every running sandbox: each
Firecracker node report (about every 20 s) and the container sweep (every
10 min). Each pass adds, per running instance, the time since the last pass
that metered it (or since its start). A mark per instance in the shared cache
holds the last metered time. A compare-and-set on the mark lets one pass
claim each interval, so replicas and overlapping passes never count it twice.

A stop or crash between two passes loses the time since the last pass
(at most one pass interval per instance). Metering never counts time it did
not see, so the count errs low. A lost mark counts the first interval from
the instance start, at most `FIRST_INTERVAL_MAX_SECONDS`. A failed counter
write loses the seconds it claimed.
"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime

from onyx.cache.factory import get_shared_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.enums import UsageType
from onyx.microvm.models import HarnessBackend, NodeStateReport
from onyx.sandbox_proxy.sandbox_identity.signed import is_allowed_tenant_id
from onyx.server.features.sandbox.models import RunningSandbox
from onyx.server.metrics.sandbox_usage import record_sandbox_run_seconds
from onyx.server.usage_limits import record_usage
from onyx.utils.logger import setup_logger

logger = setup_logger()

_MARK_PREFIX = "sandbox_usage:metered:"
# Renewed by every pass that meters the instance.
_MARK_TTL_SECONDS = 24 * 3600
# Longer than the container sweep interval (10 min).
FIRST_INTERVAL_MAX_SECONDS = 15 * 60


def metering_mark_key(
    backend: HarnessBackend, tenant_id: str, instance_key: str
) -> str:
    """The shared-cache key that holds when an instance was last metered."""
    return f"{_MARK_PREFIX}{backend.value}:{tenant_id}:{instance_key}"


def _claim_seconds(
    cache: CacheBackend, backend: HarnessBackend, sandbox: RunningSandbox, now: float
) -> float:
    """The seconds since the instance was last metered, claimed for this pass.
    0 when another pass claimed them first."""
    key = metering_mark_key(backend, sandbox.tenant_id, sandbox.instance_key)
    previous = cache.get(key)
    if previous is None:
        started = sandbox.started_at.timestamp() if sandbox.started_at else now
        seconds = min(max(now - started, 0.0), FIRST_INTERVAL_MAX_SECONDS)
        if not cache.set_if_absent(key, repr(now), ex=_MARK_TTL_SECONDS):
            return 0.0
        return seconds
    seconds = now - float(previous)
    if seconds <= 0:
        return 0.0
    if not cache.replace_if_value(key, previous, repr(now), ex=_MARK_TTL_SECONDS):
        return 0.0
    return seconds


def meter_running_sandboxes(
    backend: HarnessBackend, running: Sequence[RunningSandbox], now: datetime
) -> dict[str, float]:
    """Add the run time of `running` since the last pass to each tenant's
    usage. Returns the seconds recorded per tenant. Never raises: metering must
    not break the pass that calls it."""
    per_tenant: dict[str, float] = defaultdict(float)
    try:
        cache = get_shared_cache_backend()
        now_ts = now.timestamp()
        for sandbox in running:
            per_tenant[sandbox.tenant_id] += _claim_seconds(
                cache, backend, sandbox, now_ts
            )
    except Exception:
        logger.exception("sandbox_usage_meter_failed backend=%s", backend.value)
    recorded: dict[str, float] = {}
    for tenant_id, seconds in per_tenant.items():
        if seconds <= 0:
            continue
        try:
            with get_session_with_tenant(tenant_id=tenant_id) as db_session:
                record_usage(db_session, UsageType.SANDBOX_SECONDS, seconds, tenant_id)
                db_session.commit()
        except Exception:
            logger.exception(
                "sandbox_usage_record_failed backend=%s tenant=%s seconds=%.1f",
                backend.value,
                tenant_id,
                seconds,
            )
            continue
        record_sandbox_run_seconds(backend, seconds)
        recorded[tenant_id] = seconds
    return recorded


def meter_node_report(
    report: NodeStateReport, observed_at: datetime
) -> dict[str, float]:
    """Meter the live VMs of one verified Firecracker node report, up to
    `observed_at`: when the report arrived, before reconciliation could stop
    any of its VMs."""
    running = [
        RunningSandbox(
            tenant_id=vm.tenant_id,
            instance_key=f"{report.node_id}/{vm.sandbox_id}/{vm.attempt}/{vm.generation}",
            started_at=vm.started_at,
        )
        for vm in report.vms
        if vm.state.is_live() and is_allowed_tenant_id(vm.tenant_id)
    ]
    return meter_running_sandboxes(HarnessBackend.FIRECRACKER, running, observed_at)
