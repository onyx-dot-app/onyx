"""Fair-use limits on harness sandbox starts (on by default on multi-tenant
cloud only, `SANDBOX_FAIR_USE_LIMITS_ENABLED`).

A tenant is paying or non-paying from its billing (EE
`get_tenant_sandbox_plan`; CE: always paying, no seat count). Limits:
- non-paying: `SANDBOX_NON_PAYING_MAX_PER_TENANT` running sandboxes per
  tenant; with `SANDBOX_NON_PAYING_CLUSTER_SHARE_PERCENT` above 0 (default
  0, off), all non-paying tenants together at most that share of the
  cluster capacity;
- paying: `SANDBOX_PAID_MAX_PER_SEAT` per seat, at most
  `SANDBOX_PAID_MAX_PER_TENANT`.
Non-paying sandboxes also stop sooner when idle
(`SANDBOX_NON_PAYING_IDLE_TIMEOUT_SECONDS`).

A tenant whose mode refuses the start (`tenant_mode`) gets none, also with
the limits off.

Only a new start is checked (`sandbox_start_admission`, called by each
backend before it creates a VM or container); a running sandbox is never
stopped by a limit. A refused start raises `SandboxBusyError`, which the
sandbox tools return to the model as a tool error.

State: a set of admitted sandboxes per tenant (tenant cache) and a set of
admitted non-paying sandboxes (shared cache), which also gives the idle
stop its tier without a billing read. A check holds the tenant lock and
drops the tenant's members that no longer run: no start mark (a TTL; a
failed start whose VM or container may still run keeps it), no container
record that the container sweep saw lately or that has recent activity,
and no placement on a live Firecracker node. So no stop path needs to
update the sets. The cluster share takes no cluster lock: concurrent starts
can overshoot it a little, which a soft cap allows. Cache errors propagate
like the rest of the start; a tenant lock wait that runs out lets the start
run unchecked.
"""

import math
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from uuid import UUID

from onyx.cache.factory import get_cache_backend, get_shared_cache_backend
from onyx.cache.interface import (
    CACHE_TRANSIENT_ERRORS,
    CacheBackend,
    CacheLock,
    CacheLockLostError,
)
from onyx.configs.sandbox_configs import (
    CONTAINER_HARNESS_ENABLED,
    SANDBOX_FAIR_USE_CONTAINER_CAPACITY,
    SANDBOX_FAIR_USE_LIMITS_ENABLED,
    SANDBOX_HARNESS_IDLE_TIMEOUT_SECONDS,
    SANDBOX_NON_PAYING_CLUSTER_SHARE_PERCENT,
    SANDBOX_NON_PAYING_IDLE_TIMEOUT_SECONDS,
    SANDBOX_NON_PAYING_MAX_PER_TENANT,
    SANDBOX_PAID_MAX_PER_SEAT,
    SANDBOX_PAID_MAX_PER_TENANT,
)
from onyx.microvm.availability import nodes_accepting_new_sandboxes
from onyx.microvm.configs import HARNESS_SANDBOX_ENABLED
from onyx.microvm.models import HarnessBackend
from onyx.microvm.registry import get_live_node, get_sandbox_placement
from onyx.server.features.sandbox.container.state import get_container_record
from onyx.server.features.sandbox.harness_base import HarnessSandboxError
from onyx.server.features.sandbox.models import SandboxTier, TenantSandboxPlan
from onyx.server.features.sandbox.tenant_mode import check_new_sandbox_start
from onyx.server.metrics.sandbox_fair_use import (
    SandboxStartOutcome,
    record_non_paying_usage,
    record_sandbox_start,
)
from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import fetch_versioned_implementation

logger = setup_logger()

_TENANT_SET_KEY = "sandbox_fair_use:running"
_NON_PAYING_SET_KEY = "sandbox_fair_use:non_paying"
_STARTING_PREFIX = "sandbox_fair_use:starting:"
_TENANT_LOCK = "sandbox_fair_use:tenant_lock"
# Longer than any start (placement retries, a container start and its lock
# wait), so a start in progress counts until its record exists.
START_MARK_SECONDS = 600
_LOCK_LEASE_SECONDS = 60
_LOCK_WAIT_SECONDS = 15.0
_MAX_MEMBERS = 100_000
_CONTAINER_SEEN_PREFIX = "sandbox_fair_use:container_seen:"
# Three container sweeps (every 10 min): one missed sweep keeps the mark.
_CONTAINER_SEEN_SECONDS = 1800
# A record with activity this recent counts before the first sweep sees it.
_CONTAINER_RECORD_COUNTS_SECONDS = (
    SANDBOX_HARNESS_IDLE_TIMEOUT_SECONDS + START_MARK_SECONDS
)


class SandboxBusyError(HarnessSandboxError):
    """A fair-use limit refused a new sandbox start."""

    def __init__(self, message: str, outcome: SandboxStartOutcome) -> None:
        super().__init__(message)
        self.outcome: SandboxStartOutcome = outcome


def get_tenant_sandbox_plan(tenant_id: str) -> TenantSandboxPlan:  # noqa: ARG001
    """CE has no billing: every tenant is paying, with no seat count."""
    return TenantSandboxPlan(tier=SandboxTier.PAYING)


def tenant_sandbox_plan(tenant_id: str) -> TenantSandboxPlan:
    fn = fetch_versioned_implementation(
        "onyx.server.features.sandbox.fair_use", "get_tenant_sandbox_plan"
    )
    plan: TenantSandboxPlan = fn(tenant_id)
    return plan


def tenant_sandbox_limit(plan: TenantSandboxPlan) -> int:
    if plan.tier is SandboxTier.NON_PAYING:
        return SANDBOX_NON_PAYING_MAX_PER_TENANT
    if plan.seats is None:
        return SANDBOX_PAID_MAX_PER_TENANT
    per_seats = math.floor(max(plan.seats, 1) * SANDBOX_PAID_MAX_PER_SEAT)
    return min(SANDBOX_PAID_MAX_PER_TENANT, max(per_seats, 1))


def _non_paying_member(tenant_id: str, sandbox_id: UUID) -> str:
    return f"{tenant_id}/{sandbox_id}"


def is_idle_for_tenant(
    tenant_id: str, sandbox_id: UUID, idle_seconds: float, timeout: int
) -> bool:
    """Whether a sandbox idle for `idle_seconds` should stop: past the
    backend's `timeout`, or past the shorter non-paying timeout when its
    start admitted it as non-paying. No billing read: the node report and
    the container sweep call it."""
    if idle_seconds >= timeout:
        return True
    if not SANDBOX_FAIR_USE_LIMITS_ENABLED:
        return False
    if idle_seconds < min(timeout, SANDBOX_NON_PAYING_IDLE_TIMEOUT_SECONDS):
        return False
    return get_shared_cache_backend().set_contains(
        _NON_PAYING_SET_KEY, _non_paying_member(tenant_id, sandbox_id)
    )


def cluster_sandbox_capacity(shared_cache: CacheBackend, now: int) -> int:
    """VM caps of the Firecracker nodes that accept new sandboxes, plus the
    configured container capacity. 0 when unknown, also when a node reports
    no cap (`max_vms` 0)."""
    capacity = 0
    if HARNESS_SANDBOX_ENABLED:
        for node in nodes_accepting_new_sandboxes(shared_cache, now):
            if not node.max_vms:
                return 0
            capacity += node.max_vms
    if CONTAINER_HARNESS_ENABLED:
        if SANDBOX_FAIR_USE_CONTAINER_CAPACITY <= 0:
            return 0
        capacity += SANDBOX_FAIR_USE_CONTAINER_CAPACITY
    return capacity


def non_paying_share_limit(capacity: int) -> int | None:
    """None when the capacity is unknown: the share is not enforced."""
    if capacity <= 0:
        return None
    return math.floor(capacity * SANDBOX_NON_PAYING_CLUSTER_SHARE_PERCENT / 100)


class _Liveness:
    """Whether a sandbox still uses capacity, with node reads cached for one
    check."""

    def __init__(self, shared_cache: CacheBackend, now: int) -> None:
        self._shared_cache = shared_cache
        self._now = now
        self._nodes: dict[str, bool] = {}

    def _node_up(self, node_id: str) -> bool:
        up = self._nodes.get(node_id)
        if up is None:
            up = get_live_node(self._shared_cache, node_id, self._now) is not None
            self._nodes[node_id] = up
        return up

    def running(self, tenant_id: str, sandbox_id: UUID) -> bool:
        """A start in progress or just ended without a known outcome (start
        mark), a container that the sweep saw or that has recent activity,
        or a placement on a live node."""
        tenant_cache = get_cache_backend(tenant_id=tenant_id)
        if tenant_cache.exists(_STARTING_PREFIX + str(sandbox_id)):
            return True
        record = get_container_record(tenant_cache, sandbox_id)
        # A record has no TTL and outlives a pod that Kubernetes deleted: it
        # counts while the container sweep sees its container, or while its
        # activity is recent.
        if record is not None and (
            self._now - record.last_active < _CONTAINER_RECORD_COUNTS_SECONDS
            or tenant_cache.exists(_CONTAINER_SEEN_PREFIX + str(sandbox_id))
        ):
            return True
        placement = get_sandbox_placement(tenant_cache, sandbox_id)
        return placement is not None and self._node_up(placement.node_id)


def mark_container_seen(tenant_id: str, sandbox_id: UUID) -> None:
    """The container sweep found the sandbox's running container."""
    if not SANDBOX_FAIR_USE_LIMITS_ENABLED:
        return
    get_cache_backend(tenant_id=tenant_id).set(
        _CONTAINER_SEEN_PREFIX + str(sandbox_id), b"1", ex=_CONTAINER_SEEN_SECONDS
    )


def _running_tenant_sandboxes(
    tenant_cache: CacheBackend,
    shared_cache: CacheBackend,
    tenant_id: str,
    exclude: UUID,
    liveness: _Liveness,
) -> int:
    """The tenant's running sandboxes other than `exclude`; drops the others
    from the tenant set and the non-paying set. Hold the tenant lock."""
    count = 0
    for raw in tenant_cache.set_members(_TENANT_SET_KEY, limit=_MAX_MEMBERS):
        sandbox_id = UUID(raw.decode())
        if sandbox_id == exclude:
            continue
        if liveness.running(tenant_id, sandbox_id):
            count += 1
        else:
            tenant_cache.set_remove(_TENANT_SET_KEY, raw)
            shared_cache.set_remove(
                _NON_PAYING_SET_KEY, _non_paying_member(tenant_id, sandbox_id)
            )
    return count


def _running_non_paying_sandboxes(
    shared_cache: CacheBackend, exclude: str, liveness: _Liveness
) -> int:
    """All non-paying running sandboxes other than `exclude`; drops the
    others. Runs only while the cluster share is on."""
    count = 0
    for raw in shared_cache.set_members(_NON_PAYING_SET_KEY, limit=_MAX_MEMBERS):
        member = raw.decode()
        if member == exclude:
            continue
        tenant_id, _, sandbox_id = member.partition("/")
        if liveness.running(tenant_id, UUID(sandbox_id)):
            count += 1
        else:
            _drop_other_tenant_member(shared_cache, raw, tenant_id, UUID(sandbox_id))
    return count


def remove_tenant_from_non_paying(shared_cache: CacheBackend, tenant_id: str) -> int:
    """Remove every member of one tenant from the shared non-paying set, for a
    tenant whose data is deleted. Returns how many were removed."""
    prefix = f"{tenant_id}/"
    removed = 0
    for raw in shared_cache.set_members(_NON_PAYING_SET_KEY, limit=_MAX_MEMBERS):
        if raw.decode().startswith(prefix):
            shared_cache.set_remove(_NON_PAYING_SET_KEY, raw)
            removed += 1
    return removed


def _drop_other_tenant_member(
    shared_cache: CacheBackend, raw: bytes, tenant_id: str, sandbox_id: UUID
) -> None:
    """Drop another tenant's stopped member under that tenant's lock, after a
    second look: a start of that sandbox records it under the same lock, so
    the drop never erases a new start. A held lock skips the drop; that
    tenant's own check drops it later."""
    tenant_cache = get_cache_backend(tenant_id=tenant_id)
    lock = tenant_cache.lock(_TENANT_LOCK, timeout=_LOCK_LEASE_SECONDS)
    if not lock.acquire(blocking=False):
        return
    try:
        fresh = _Liveness(shared_cache, int(time.time()))
        if not fresh.running(tenant_id, sandbox_id):
            shared_cache.set_remove(_NON_PAYING_SET_KEY, raw)
    finally:
        _release(lock)


def _release(lock: CacheLock) -> None:
    """Best effort: a lost lock or a cache error must not fail the sandbox
    call. A Redis lease expires on its own; a Postgres advisory lock ends
    with its session."""
    try:
        if lock.owned():
            lock.release()
    except (*CACHE_TRANSIENT_ERRORS, CacheLockLostError):
        logger.warning("sandbox_fair_use_lock_release_failed", exc_info=True)


def _busy_message(plan: TenantSandboxPlan, limit: int) -> str:
    if plan.tier is SandboxTier.NON_PAYING:
        allowance = f"Your trial plan allows {limit} running sandboxes at once"
    else:
        allowance = f"Your plan allows {limit} running sandboxes at once"
    idle_minutes = max(1, SANDBOX_NON_PAYING_IDLE_TIMEOUT_SECONDS // 60)
    stop = (
        f"A sandbox stops after {idle_minutes} idle minutes."
        if plan.tier is SandboxTier.NON_PAYING
        else "A sandbox stops after it is idle for a while."
    )
    return (
        f"Sandboxes are busy. {allowance}, one per user, and they are all in "
        f"use. Try again after another user's sandbox stops. {stop}"
    )


def _record_start(
    tenant_cache: CacheBackend,
    shared_cache: CacheBackend,
    tenant_id: str,
    sandbox_id: UUID,
    plan: TenantSandboxPlan,
) -> None:
    """The start mark first: a check that sees the member also sees it."""
    member = _non_paying_member(tenant_id, sandbox_id)
    tenant_cache.set(_STARTING_PREFIX + str(sandbox_id), b"1", ex=START_MARK_SECONDS)
    tenant_cache.set_add(_TENANT_SET_KEY, str(sandbox_id))
    if plan.tier is SandboxTier.NON_PAYING:
        shared_cache.set_add(_NON_PAYING_SET_KEY, member)
    else:
        # A tenant that started paying: its sandbox leaves the non-paying set.
        shared_cache.set_remove(_NON_PAYING_SET_KEY, member)


def _admit(
    tenant_id: str,
    sandbox_id: UUID,
    plan: TenantSandboxPlan,
    tenant_cache: CacheBackend,
) -> SandboxStartOutcome:
    """Check the limits and record the start. Raises SandboxBusyError."""
    shared_cache = get_shared_cache_backend()
    now = int(time.time())
    liveness = _Liveness(shared_cache, now)
    lock = tenant_cache.lock(_TENANT_LOCK, timeout=_LOCK_LEASE_SECONDS)
    if not lock.acquire(blocking_timeout=_LOCK_WAIT_SECONDS):
        logger.warning(
            "sandbox_fair_use_lock_wait_ended tenant=%s sandbox=%s",
            tenant_id,
            sandbox_id,
        )
        _record_start(tenant_cache, shared_cache, tenant_id, sandbox_id, plan)
        return "unchecked"
    try:
        limit = tenant_sandbox_limit(plan)
        running = _running_tenant_sandboxes(
            tenant_cache, shared_cache, tenant_id, sandbox_id, liveness
        )
        if running >= limit:
            logger.info(
                "sandbox_fair_use_refused tenant=%s sandbox=%s tier=%s reason=tenant_limit running=%d limit=%d",
                tenant_id,
                sandbox_id,
                plan.tier.value,
                running,
                limit,
            )
            raise SandboxBusyError(_busy_message(plan, limit), "tenant_limit")
        if (
            plan.tier is SandboxTier.NON_PAYING
            and SANDBOX_NON_PAYING_CLUSTER_SHARE_PERCENT > 0
        ):
            capacity = cluster_sandbox_capacity(shared_cache, now)
            share_limit = non_paying_share_limit(capacity)
            share_running = (
                0
                if share_limit is None
                else _running_non_paying_sandboxes(
                    shared_cache, _non_paying_member(tenant_id, sandbox_id), liveness
                )
            )
            if share_limit is not None and share_running >= share_limit:
                record_non_paying_usage(share_running, share_limit, capacity)
                logger.info(
                    "sandbox_fair_use_refused tenant=%s sandbox=%s tier=%s reason=cluster_share running=%d limit=%d",
                    tenant_id,
                    sandbox_id,
                    plan.tier.value,
                    share_running,
                    share_limit,
                )
                raise SandboxBusyError(
                    "Sandboxes are busy right now. Try again in a few minutes.",
                    "cluster_share_limit",
                )
            record_non_paying_usage(share_running + 1, share_limit, capacity)
        _record_start(tenant_cache, shared_cache, tenant_id, sandbox_id, plan)
        return "admitted"
    finally:
        _release(lock)


def _end_start_mark(
    tenant_cache: CacheBackend, sandbox_id: UUID, *, keep: bool
) -> None:
    if keep:
        return
    try:
        tenant_cache.delete(_STARTING_PREFIX + str(sandbox_id))
    except CACHE_TRANSIENT_ERRORS:
        logger.warning(
            "sandbox_fair_use_start_mark_delete_failed sandbox=%s", sandbox_id
        )


def _may_still_run(start_may_run: Callable[[], bool]) -> bool:
    """After a failed start; a cache error keeps the mark (it expires)."""
    try:
        return start_may_run()
    except CACHE_TRANSIENT_ERRORS:
        return True


@contextmanager
def sandbox_start_admission(
    tenant_id: str,
    sandbox_id: UUID,
    *,
    backend: HarnessBackend,
    start_may_run: Callable[[], bool],
) -> Iterator[None]:
    """Wrap a call that starts the sandbox. Raises SandboxBusyError when a
    fair-use limit refuses the start; cache errors propagate.

    The start mark counts the sandbox until its record exists: a start that
    succeeds deletes it. A failed start keeps it when `start_may_run()` (its
    VM or container may still run); the mark then expires after
    `START_MARK_SECONDS`, by which time such a VM is adopted into a
    placement or stopped as an orphan.

    Raises SandboxTurnedOffError when the tenant's mode refuses `backend`."""
    check_new_sandbox_start(tenant_id, sandbox_id, backend)
    if not SANDBOX_FAIR_USE_LIMITS_ENABLED:
        yield
        return
    plan = tenant_sandbox_plan(tenant_id)
    tenant_cache = get_cache_backend(tenant_id=tenant_id)
    try:
        outcome = _admit(tenant_id, sandbox_id, plan, tenant_cache)
    except SandboxBusyError as e:
        record_sandbox_start(plan.tier.value, e.outcome)
        raise
    record_sandbox_start(plan.tier.value, outcome)
    try:
        yield
    except BaseException:
        _end_start_mark(tenant_cache, sandbox_id, keep=_may_still_run(start_may_run))
        raise
    _end_start_mark(tenant_cache, sandbox_id, keep=False)
