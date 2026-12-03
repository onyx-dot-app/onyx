"""Prometheus metrics for the fair-use limits on harness sandbox starts
(`server/features/sandbox/fair_use.py`).

Labels are closed enums (tier, outcome); no tenant label. The gauges hold the
values that the last non-paying start check in this process read, so they
move only when a non-paying sandbox starts while the cluster share is on.
"""

from typing import Literal

from prometheus_client import Counter, Gauge

SandboxStartOutcome = Literal[
    "admitted", "tenant_limit", "cluster_share_limit", "unchecked"
]

# The tier of an unchecked start whose running check failed: no billing read.
UNKNOWN_TIER = "unknown"

SANDBOX_STARTS = Counter(
    "onyx_sandbox_fair_use_starts_total",
    "New harness sandbox starts by tenant tier (paying, non_paying, or unknown "
    "when the check failed before the billing read) and fair-use outcome. "
    "'unchecked' starts ran without a check: a cache error, or a fair-use "
    "lock wait that ran out.",
    ["tier", "outcome"],
)
NON_PAYING_RUNNING = Gauge(
    "onyx_sandbox_fair_use_non_paying_running",
    "Running sandboxes of all non-paying tenants, at the last non-paying start.",
    multiprocess_mode="mostrecent",
)
NON_PAYING_LIMIT = Gauge(
    "onyx_sandbox_fair_use_non_paying_limit",
    "Most running sandboxes that all non-paying tenants may hold together "
    "(-1: the cluster capacity is unknown, no limit).",
    multiprocess_mode="mostrecent",
)
CLUSTER_CAPACITY = Gauge(
    "onyx_sandbox_fair_use_cluster_capacity",
    "Sandbox capacity of the cluster: VM caps of live Firecracker nodes that "
    "are not draining, plus the configured container backend capacity.",
    multiprocess_mode="mostrecent",
)


def record_sandbox_start(tier: str, outcome: SandboxStartOutcome) -> None:
    SANDBOX_STARTS.labels(tier=tier, outcome=outcome).inc()


def record_non_paying_usage(running: int, limit: int | None, capacity: int) -> None:
    NON_PAYING_RUNNING.set(running)
    NON_PAYING_LIMIT.set(-1 if limit is None else limit)
    CLUSTER_CAPACITY.set(capacity)
