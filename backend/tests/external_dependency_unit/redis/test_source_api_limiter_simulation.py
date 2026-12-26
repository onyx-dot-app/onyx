"""The source-API limiter against a simulated Google, on simulated time.

In run R5 on idxbench, the Drive budget was 600 requests a second and Google
accepted about 150 a second, a share of 0.25. The budget made a sawtooth:
it grew from the floor of 0.1 to 0.45-0.65, Google refused a burst, and 3-4
storm cuts in a row took it back to the floor. Group sync starved behind
the conversion threads.

This simulation keeps the shares. The limiter's times are 40 times shorter,
and Google's minute is 1.5 s, so few requests cover many minutes. Google
accepts at most its quota in any minute and refuses the rest. A refusal
reaches the caller after the request's latency, so a burst sends refusals
after the cut that it caused.

The limiter code, its threads and its Redis scripts are the real ones. Only
their clock is simulated, so no test here waits for real time.
"""

import collections
import random
import statistics
from collections.abc import Callable
from functools import partial
from uuid import uuid4

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors import source_api_limiter
from onyx.connectors.models import ConnectorStopSignal
from onyx.connectors.source_api_limiter import RedisSourceApiLimiter, SourceApiBudget
from onyx.redis import redis_rate_window
from onyx.redis.redis_pool import get_redis_client
from tests.external_dependency_unit import virtual_time
from tests.external_dependency_unit.virtual_time import VirtualClock

_API = "drive"
_SPEED = 40.0
_SCALE = 1 / _SPEED
# The budget: 400 requests a second, in windows of 10 bench seconds.
_BUDGET_PER_SECOND = 400
_GOOGLE_SHARE = 0.25
_GOOGLE_MINUTE = 60 * _SCALE
_LATENCY = 2 * _SCALE
_CONVERSION_THREADS = 32
_RUN_SECONDS = 60.0
# The last part of the run, when the budget must have settled.
_SETTLED_SECONDS = 48.0


class _Google:
    """Accepts at most its quota of requests in any window."""

    def __init__(self, clock: VirtualClock, quota: int, window_seconds: float) -> None:
        self._clock = clock
        self._quota = quota
        self._window_seconds = window_seconds
        self._accepted: collections.deque[float] = collections.deque()
        self.answers: list[tuple[float, bool]] = []

    def send(self) -> bool:
        now = self._clock.monotonic()
        while self._accepted and self._accepted[0] <= now - self._window_seconds:
            self._accepted.popleft()
        accepted = len(self._accepted) < self._quota
        if accepted:
            self._accepted.append(now)
        self.answers.append((now, accepted))
        return accepted


def _latencies() -> Callable[[], float]:
    """The latency of each request. It varies, as in a real service: with one
    fixed value, the simulated callers move in step and send in bursts."""
    rng = random.Random(0)
    return lambda: _LATENCY * rng.uniform(0.5, 1.5)


class _BucketGoogle:
    """Accepts at most its quota of requests in each fixed bucket of time."""

    def __init__(self, clock: VirtualClock, quota: int, bucket_seconds: float) -> None:
        self._clock = clock
        self._quota = quota
        self._bucket_seconds = bucket_seconds
        self._requests: collections.Counter[int] = collections.Counter()
        self.answers: list[bool] = []

    def send(self) -> bool:
        bucket = int(self._clock.monotonic() / self._bucket_seconds)
        self._requests[bucket] += 1
        accepted = self._requests[bucket] <= self._quota
        self.answers.append(accepted)
        return accepted


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> VirtualClock:
    """The clock of the limiter, whose times are 40 times shorter."""
    module = redis_rate_window
    for name, seconds in (
        ("REFUSAL_WINDOW_SECONDS", module.REFUSAL_WINDOW_SECONDS),
        ("CUT_HOLD_SECONDS", module.CUT_HOLD_SECONDS),
        ("STORM_RECUT_SECONDS", module.STORM_RECUT_SECONDS),
        ("GROW_INTERVAL_SECONDS", module.GROW_INTERVAL_SECONDS),
    ):
        monkeypatch.setattr(module, name, seconds * _SCALE)
    clock = VirtualClock()
    virtual_time.install(monkeypatch, clock)
    return clock


def _limiter(
    tenant_id: str,
    credential_key: str,
    start_share: float | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> RedisSourceApiLimiter:
    return RedisSourceApiLimiter(
        tenant_id,
        credential_key,
        {
            _API: SourceApiBudget(
                per_credential=int(_BUDGET_PER_SECOND * 60 * _SCALE),
                period_seconds=60 * _SCALE,
                window_seconds=10 * _SCALE,
                count_requests=True,
                start_share=start_share,
            )
        },
        should_stop,
        source=DocumentSource.GOOGLE_DRIVE,
    )


def test_the_budget_settles_near_the_rate_that_google_accepts(
    tenant_id: str, clock: VirtualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    limiter = _limiter(tenant_id, f"google_drive:{uuid4().hex}")
    window = limiter.credential_window(_API)
    assert window is not None
    window_key = window.key
    google = _Google(
        clock,
        int(_BUDGET_PER_SECOND * _GOOGLE_SHARE * 60 * _SCALE),
        _GOOGLE_MINUTE,
    )

    cuts: list[float] = []
    record_cut = source_api_limiter.record_limiter_cut

    def recording_cut(
        source: str, api: str, scope: source_api_limiter.LimiterScope
    ) -> None:
        cuts.append(clock.monotonic())
        record_cut(source, api, scope)

    monkeypatch.setattr(source_api_limiter, "record_limiter_cut", recording_cut)

    started = clock.monotonic()
    end_at = started + _RUN_SECONDS
    sync_waits: list[float] = []
    latency = _latencies()
    conversion_waits: list[float] = []

    def caller(bulk: bool, waits: list[float]) -> None:
        while clock.monotonic() < end_at:
            asked = clock.monotonic()
            limiter.acquire(_API, 1, bulk=bulk)
            waits.append(clock.monotonic() - asked)
            accepted = google.send()
            clock.sleep(latency())
            if not accepted:
                limiter.report_rate_limit(_API, None, user_scope=False)

    factors: list[tuple[float, float]] = []
    client = get_redis_client(tenant_id=tenant_id)

    def sample() -> None:
        while clock.monotonic() < end_at:
            factor = client.hget(f"{window_key}:meta", "factor")
            factors.append(
                (clock.monotonic(), float(factor) if factor is not None else 1.0)
            )
            clock.sleep(0.05)

    clock.run(
        [partial(caller, True, conversion_waits) for _ in range(_CONVERSION_THREADS)]
        # One thread of listing calls, one after the other, as group sync.
        + [partial(caller, False, sync_waits), sample]
    )

    settled_from = started + _RUN_SECONDS - _SETTLED_SECONDS
    settled = [factor for at, factor in factors if at >= settled_from]
    mean = statistics.mean(settled)
    summary = (mean, min(settled), max(settled), [at - started for at in cuts])
    assert 0.2 <= mean <= 0.32, summary
    assert min(settled) >= 0.15, summary
    assert max(settled) <= 0.4, summary

    # One burst gives one cut: after the burst at the start, no cut follows
    # another in the same hold.
    settled_cuts = [at for at in cuts if at >= settled_from]
    gaps = [
        later - earlier
        for earlier, later in zip(settled_cuts, settled_cuts[1:], strict=False)
    ]
    assert all(gap >= redis_rate_window.CUT_HOLD_SECONDS for gap in gaps), summary

    answers = [accepted for at, accepted in google.answers if at >= settled_from]
    refused_share = answers.count(False) / len(answers)
    assert refused_share < 0.05, (refused_share, summary)

    assert len(sync_waits) > 100
    assert statistics.median(sync_waits) < _SCALE, statistics.median(sync_waits)
    assert statistics.mean(sync_waits) * 5 < statistics.mean(conversion_waits), (
        statistics.mean(sync_waits),
        statistics.mean(conversion_waits),
    )


# Run R6 had about 2,000 conversion threads over 12 pods. Each thread held a
# place in the Redis queue and tried again every 1-5 s, and each try read up
# to 2,000 waiters, so the Redis engine ran at 96-100 % CPU. This simulation
# runs 2,000 threads in all against the same Redis. The limiter keeps the state
# of each tenant apart in a process, so one tenant for each pod acts as one
# process for each pod.
_PODS = 12
_THREADS_PER_POD = 2000 // _PODS
_GOOGLE_BUCKET = 10 * _SCALE
_POD_RUN_SECONDS = 20.0


def test_2000_threads_over_12_pods_keep_the_redis_work_flat(
    tenant_id: str, clock: VirtualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    virtual_time.install(monkeypatch, clock, redis_tenant=tenant_id)
    google = _BucketGoogle(
        clock,
        int(_BUDGET_PER_SECOND * _GOOGLE_SHARE * _GOOGLE_BUCKET),
        _GOOGLE_BUCKET,
    )
    client = get_redis_client(tenant_id=tenant_id)
    start_at = clock.monotonic()
    end_at = start_at + _POD_RUN_SECONDS
    credential_key = f"google_drive:{uuid4().hex}"
    pods = [
        _limiter(
            f"{tenant_id}_pod_{index}",
            credential_key,
            start_share=0.25,
            should_stop=lambda: clock.monotonic() >= end_at,
        )
        for index in range(_PODS)
    ]
    window = pods[0].credential_window(_API)
    assert window is not None
    window_key = window.key
    conversion_waits: list[float] = []
    sync_waits: list[float] = []
    latency = _latencies()

    def caller(limiter: RedisSourceApiLimiter, bulk: bool, waits: list[float]) -> None:
        while clock.monotonic() < end_at:
            asked = clock.monotonic()
            try:
                limiter.acquire(_API, 1, bulk=bulk)
            except ConnectorStopSignal:
                return
            waits.append(clock.monotonic() - asked)
            accepted = google.send()
            clock.sleep(latency())
            if not accepted:
                limiter.report_rate_limit(_API, None, user_scope=False)

    queued: list[int] = []
    factors: list[tuple[float, float]] = []

    def sample() -> None:
        while clock.monotonic() < end_at:
            queued.append(client.zcard(f"{window_key}:queue"))
            factor = client.hget(f"{window_key}:meta", "factor")
            factors.append((clock.monotonic(), float(factor) if factor else 0.0))
            clock.sleep(0.05)

    clock.run(
        [
            partial(caller, pod, True, conversion_waits)
            for pod in pods
            for _ in range(_THREADS_PER_POD)
        ]
        + [partial(caller, pods[0], False, sync_waits), sample]
    )

    google_refused = google.answers.count(False)
    scripts_per_second = clock.script_calls / _POD_RUN_SECONDS
    taken_per_second = (len(conversion_waits) + len(sync_waits)) / _POD_RUN_SECONDS
    summary = {
        "max_queued": max(queued),
        "scripts_per_second": scripts_per_second,
        "taken_per_second": taken_per_second,
        "google_answers": len(google.answers),
        "google_refused": google_refused,
    }

    # One caller of each pod waits in Redis, not each thread.
    assert _PODS <= max(queued) <= 2 * _PODS, summary
    assert scripts_per_second <= 5 * taken_per_second, summary

    settled_from = start_at + _POD_RUN_SECONDS / 2
    settled = [factor for at, factor in factors if at >= settled_from]
    assert 0.18 <= statistics.mean(settled) <= 0.36, (statistics.mean(settled), summary)
    assert google_refused <= 0.1 * len(google.answers), summary
    assert len(sync_waits) > 20, summary
    assert statistics.median(sync_waits) < 5 * _SCALE, statistics.median(sync_waits)
