"""Prometheus metric for sandbox run time (`server/features/sandbox/usage_metering.py`).

No tenant label: the per-tenant amount is in `tenant_usage_counter`
(`UsageType.SANDBOX_SECONDS`).
"""

from prometheus_client import Counter

from onyx.microvm.models import HarnessBackend

SANDBOX_RUN_SECONDS = Counter(
    "onyx_sandbox_run_seconds_total",
    "Wall-clock seconds that harness sandboxes ran, by backend, as metered.",
    ["backend"],
)


def record_sandbox_run_seconds(backend: HarnessBackend, seconds: float) -> None:
    SANDBOX_RUN_SECONDS.labels(backend=backend.value).inc(seconds)
