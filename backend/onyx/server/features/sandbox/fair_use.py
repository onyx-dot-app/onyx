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

Only a new start is checked (`sandbox_start_admission`, called by each
backend before it creates a VM or container); a running sandbox is never
stopped by a limit. A refused start raises `SandboxBusyError`, which the
sandbox tools return to the model as a tool error.

State: a set of admitted sandboxes per tenant (tenant cache) and, while the
share is on, one set of admitted non-paying sandboxes (shared cache). Each
check, under the tenant lock (and the non-paying lock first when the share
applies), drops the
members that no longer run: no start mark (a TTL; a failed start whose VM
may still run keeps it), no container record that the container sweep saw
lately or that has recent activity, and no placement on a live Firecracker
node. So no stop path needs to update the sets. A cache error or a lock wait that runs out
lets the start run unchecked: a cache outage must not block sandboxes.
"""

import math
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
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
from onyx.microvm.configs import HARNESS_SANDBOX_ENABLED
from onyx.microvm.registry import (
    get_live_node,
    get_node_info,
    get_sandbox_placement,
    is_node_draining,
    list_live_nodes,
)
from onyx.server.features.sandbox.container.state import get_container_record
from onyx.server.features.sandbox.harness_base import HarnessSandboxError
from onyx.server.features.sandbox.models import SandboxTier, TenantSandboxPlan
from onyx.server.metrics.sandbox_fair_use import (
    UNKNOWN_TIER,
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
_NON_PAYING_LOCK = "sandbox_fair_use:non_paying_lock"
# Longer than any start (placement retries, a container start and its lock
# wait), so a start in progress counts until its record exists.
START_MARK_SECONDS = 600
_LOCK_LEASE_SECONDS = 60
_LOCK_WAIT_SECONDS = 15.0
_END_LOCK_WAIT_SECONDS = 2.0
_MAX_MEMBERS = 100_000
_RENEW_EVERY_CHECKS = 50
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
    fn: Callable[[str], TenantSandboxPlan] = fetch_versioned_implementation(
        "onyx.server.features.sandbox.fair_use", "get_tenant_sandbox_plan"
    )
    return fn(tenant_id)


def tenant_sandbox_limit(plan: TenantSandboxPlan) -> int:
    if plan.tier is SandboxTier.NON_PAYING:
        return SANDBOX_NON_PAYING_MAX_PER_TENANT
    if plan.seats is None:
        return SANDBOX_PAID_MAX_PER_TENANT
    per_seats = math.floor(max(plan.seats, 1) * SANDBOX_PAID_MAX_PER_SEAT)
    return min(SANDBOX_PAID_MAX_PER_TENANT, max(per_seats, 1))


def is_idle_for_tenant(tenant_id: str, idle_seconds: float, timeout: int) -> bool:
    """Whether a sandbox idle for `idle_seconds` should stop: past the
    backend's `timeout`, or past the shorter non-paying timeout for a
    non-paying tenant. Billing is read only between the two timeouts."""
    if idle_seconds >= timeout:
        return True
    if not SANDBOX_FAIR_USE_LIMITS_ENABLED:
        return False
    if idle_seconds < min(timeout, SANDBOX_NON_PAYING_IDLE_TIMEOUT_SECONDS):
        return False
    return tenant_sandbox_plan(tenant_id).tier is SandboxTier.NON_PAYING


def cluster_sandbox_capacity(shared_cache: CacheBackend, now: int) -> int:
    """VM caps of the live Firecracker nodes that are not draining, plus the
    configured container capacity. 0 when unknown."""
    capacity = 0
    if HARNESS_SANDBOX_ENABLED:
        for node in list_live_nodes(shared_cache, now):
            info = get_node_info(shared_cache, node.node_id)
            if info is None or info.draining:
                continue
            if is_node_draining(shared_cache, node.node_id):
                continue
            capacity += info.max_vms
    if CONTAINER_HARNESS_ENABLED:
        capacity += SANDBOX_FAIR_USE_CONTAINER_CAPACITY
    return capacity


def _in_share(plan: TenantSandboxPlan) -> bool:
    """Whether the non-paying cluster share applies: off at 0 percent."""
    return (
        plan.tier is SandboxTier.NON_PAYING
        and SANDBOX_NON_PAYING_CLUSTER_SHARE_PERCENT > 0
    )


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
        self._checks = 0
        # The admission locks, renewed during long scans.
        self.locks: list[CacheLock] = []

    def _renew_locks(self) -> None:
        """Raises CacheLockLostError when a lock lease ran out."""
        self._checks += 1
        if self._checks % _RENEW_EVERY_CHECKS:
            return
        for lock in self.locks:
            if not lock.owned():
                raise CacheLockLostError("sandbox fair-use lock lost")
            lock.extend(_LOCK_LEASE_SECONDS)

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
        self._renew_locks()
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
    """The container sweep found the sandbox's container."""
    if not SANDBOX_FAIR_USE_LIMITS_ENABLED:
        return
    try:
        get_cache_backend(tenant_id=tenant_id).set(
            _CONTAINER_SEEN_PREFIX + str(sandbox_id),
            b"1",
            ex=_CONTAINER_SEEN_SECONDS,
        )
    except CACHE_TRANSIENT_ERRORS:
        logger.warning("sandbox_fair_use_seen_mark_failed sandbox=%s", sandbox_id)


def _non_paying_member(tenant_id: str, sandbox_id: UUID) -> str:
    return f"{tenant_id}/{sandbox_id}"


def _running_tenant_sandboxes(
    tenant_cache: CacheBackend,
    tenant_id: str,
    exclude: UUID,
    liveness: _Liveness,
) -> int:
    """The tenant's running sandboxes other than `exclude`; drops the others
    from the set. Hold the tenant lock."""
    count = 0
    for raw in tenant_cache.set_members(_TENANT_SET_KEY, limit=_MAX_MEMBERS):
        sandbox_id = UUID(raw.decode())
        if sandbox_id == exclude:
            continue
        if liveness.running(tenant_id, sandbox_id):
            count += 1
        else:
            tenant_cache.set_remove(_TENANT_SET_KEY, raw)
    return count


def _running_non_paying_sandboxes(
    shared_cache: CacheBackend, exclude: str, liveness: _Liveness
) -> int:
    """All non-paying running sandboxes other than `exclude`; drops the
    others from the set. Hold the non-paying lock."""
    count = 0
    for raw in shared_cache.set_members(_NON_PAYING_SET_KEY, limit=_MAX_MEMBERS):
        member = raw.decode()
        if member == exclude:
            continue
        tenant_id, _, sandbox_id = member.partition("/")
        if liveness.running(tenant_id, UUID(sandbox_id)):
            count += 1
        else:
            shared_cache.set_remove(_NON_PAYING_SET_KEY, raw)
    return count


def _release(lock: CacheLock) -> None:
    """Best effort: a lost lock or a cache error must not fail the sandbox
    call. A Redis lease expires on its own; a Postgres advisory lock ends
    with its session."""
    try:
        if lock.owned():
            lock.release()
    except (*CACHE_TRANSIENT_ERRORS, CacheLockLostError):
        logger.warning("sandbox_fair_use_lock_release_failed", exc_info=True)


def _hold_locks(
    stack: ExitStack,
    plan: TenantSandboxPlan,
    tenant_cache: CacheBackend,
    shared_cache: CacheBackend,
    wait_seconds: float,
) -> list[CacheLock] | None:
    """Take the locks that guard the sets the plan writes, released with
    `stack`. None, with no lock held, when a wait runs out."""
    caches = [(tenant_cache, _TENANT_LOCK)]
    if _in_share(plan):
        # The cluster lock first: every holder takes both in this order.
        caches.insert(0, (shared_cache, _NON_PAYING_LOCK))
    locks: list[CacheLock] = []
    for cache, name in caches:
        lock = cache.lock(name, timeout=_LOCK_LEASE_SECONDS)
        if not lock.acquire(blocking_timeout=wait_seconds):
            for held in locks:
                _release(held)
            return None
        stack.callback(_release, lock)
        locks.append(lock)
    return locks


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
    in_share = _in_share(plan)
    member = _non_paying_member(tenant_id, sandbox_id)
    with ExitStack() as stack:
        locks = _hold_locks(stack, plan, tenant_cache, shared_cache, _LOCK_WAIT_SECONDS)
        if locks is None:
            logger.warning(
                "sandbox_fair_use_lock_wait_ended tenant=%s sandbox=%s",
                tenant_id,
                sandbox_id,
            )
            return "unchecked"
        liveness.locks = locks

        limit = tenant_sandbox_limit(plan)
        running = _running_tenant_sandboxes(
            tenant_cache, tenant_id, sandbox_id, liveness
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
            raise SandboxBusyError(
                "Sandboxes are busy: this organization already runs the most "
                f"sandboxes that its plan allows ({limit}). "
                "Try again in a few minutes, after another sandbox stops.",
                "tenant_limit",
            )
        if in_share:
            capacity = cluster_sandbox_capacity(shared_cache, now)
            share_limit = non_paying_share_limit(capacity)
            share_running = _running_non_paying_sandboxes(
                shared_cache, member, liveness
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

        tenant_cache.set_add(_TENANT_SET_KEY, str(sandbox_id))
        if in_share:
            shared_cache.set_add(_NON_PAYING_SET_KEY, member)
        # Last: a write that fails before it leaves no mark to clean up.
        tenant_cache.set(
            _STARTING_PREFIX + str(sandbox_id), b"1", ex=START_MARK_SECONDS
        )
    return "admitted"


@contextmanager
def sandbox_start_admission(
    tenant_id: str,
    sandbox_id: UUID,
    *,
    running: Callable[[], bool],
    start_may_run: Callable[[], bool] | None = None,
) -> Iterator[None]:
    """Wrap a call that starts the sandbox unless `running()` (read only
    when the limits are on). Raises SandboxBusyError when a fair-use limit
    refuses the start.

    The start mark counts the sandbox until its record exists: a start that
    succeeds deletes it. A failed start deletes it only when
    `start_may_run()` is False; else the mark expires after
    `START_MARK_SECONDS`, by which time a VM with an unknown Create outcome
    is adopted into a placement or stopped as an orphan."""
    if not SANDBOX_FAIR_USE_LIMITS_ENABLED:
        yield
        return
    runs = _runs(tenant_id, sandbox_id, running)
    if runs is None:
        # No billing read: with the cache down it would call the control
        # plane on the start path.
        record_sandbox_start(UNKNOWN_TIER, "unchecked")
    if runs is not False:
        yield
        return
    plan = tenant_sandbox_plan(tenant_id)
    tenant_cache = get_cache_backend(tenant_id=tenant_id)
    outcome: SandboxStartOutcome
    try:
        outcome = _admit(tenant_id, sandbox_id, plan, tenant_cache)
    except SandboxBusyError as e:
        record_sandbox_start(plan.tier.value, e.outcome)
        raise
    except (*CACHE_TRANSIENT_ERRORS, CacheLockLostError):
        logger.warning(
            "sandbox_fair_use_check_failed tenant=%s sandbox=%s",
            tenant_id,
            sandbox_id,
            exc_info=True,
        )
        outcome = "unchecked"
    record_sandbox_start(plan.tier.value, outcome)
    try:
        yield
    except BaseException:
        if outcome == "admitted" and start_may_run is not None:
            _end_start_mark(tenant_cache, sandbox_id, keep=start_may_run)
        raise
    # An unchecked start joins the sets too, so later checks count it.
    _end_started(tenant_cache, tenant_id, sandbox_id, plan)


def _runs(tenant_id: str, sandbox_id: UUID, running: Callable[[], bool]) -> bool | None:
    """`running()`, or None on a cache error: the start runs unchecked."""
    try:
        return running()
    except CACHE_TRANSIENT_ERRORS:
        logger.warning(
            "sandbox_fair_use_check_failed tenant=%s sandbox=%s",
            tenant_id,
            sandbox_id,
            exc_info=True,
        )
        return None


def _end_started(
    tenant_cache: CacheBackend,
    tenant_id: str,
    sandbox_id: UUID,
    plan: TenantSandboxPlan,
) -> None:
    """After a start that succeeded: add the sandbox to its sets again,
    under the locks so that no scan drops it after the add (a check may have
    dropped it if the start outlived its mark, or never added it if the start
    ran unchecked). Then delete the mark: its record now counts it."""
    shared_cache = get_shared_cache_backend()
    try:
        with ExitStack() as stack:
            # A short wait: the sandbox already runs and the call waits.
            held = _hold_locks(
                stack, plan, tenant_cache, shared_cache, _END_LOCK_WAIT_SECONDS
            )
            if held is None:
                # Best effort without the locks: a scan that read the
                # sandbox as stopped before its record existed may still
                # drop it; the next start of this sandbox adds it again.
                logger.warning(
                    "sandbox_fair_use_membership_lock_wait_ended sandbox=%s",
                    sandbox_id,
                )
            tenant_cache.set_add(_TENANT_SET_KEY, str(sandbox_id))
            if _in_share(plan):
                shared_cache.set_add(
                    _NON_PAYING_SET_KEY, _non_paying_member(tenant_id, sandbox_id)
                )
    except (*CACHE_TRANSIENT_ERRORS, CacheLockLostError):
        logger.warning(
            "sandbox_fair_use_membership_write_failed sandbox=%s", sandbox_id
        )
    _end_start_mark(tenant_cache, sandbox_id, keep=lambda: False)


def _end_start_mark(
    tenant_cache: CacheBackend, sandbox_id: UUID, *, keep: Callable[[], bool]
) -> None:
    try:
        if not keep():
            tenant_cache.delete(_STARTING_PREFIX + str(sandbox_id))
    except CACHE_TRANSIENT_ERRORS:
        logger.warning(
            "sandbox_fair_use_start_mark_delete_failed sandbox=%s", sandbox_id
        )
