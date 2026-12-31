"""A global limit on indexing embedding requests.

All docprocessing workers of a tenant share one window in Redis, so the limit
holds across pods. A worker that finds the window full, or that a provider
rate-limits, does not fail: it blocks and tries again (self-hosted: about once
a minute, for up to six hours). With `worker_prefetch_multiplier = 1` and late
acks, a blocked worker thread takes no new Celery task, which pushes back on
the queue.
"""

import asyncio
import random
import threading
import time
from collections.abc import Callable, Iterator

from onyx.configs.app_configs import EMBEDDING_RATE_LIMIT_MAX_WAIT_SECONDS
from onyx.connectors.models import ConnectorStopSignal

# no-direct-redis: allow window shared by Celery docprocessing workers
from onyx.redis.redis_pool import get_redis_client
from onyx.redis.redis_rate_window import RateWindow, RedisRateWindows
from onyx.server.settings.store import load_settings
from onyx.utils.logger import setup_logger
from shared_configs.configs import MULTI_TENANT
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

# The window's key in Redis. Before the shared rate window, the key was
# "embedding_rate_limit:request_times" with another data type, so this one
# has a new name. During a rolling upgrade, old and new pods count apart.
_WINDOW_KEY = "embedding_rate_limit:window"

# Self-hosted: a blocked request tries again about once a minute, for up to
# six hours. Cloud workers are shared by all tenants, so one tenant's limit must
# not hold them for long: back off exponentially and give up after a minute.
_RETRY_INTERVAL_SECONDS = 60.0
_RETRY_INTERVAL_JITTER_SECONDS = 10.0
_CLOUD_BACKOFF_SCALE_SECONDS = 1.0
_CLOUD_BACKOFF_JITTER_RATIO = 0.1
_MAX_TOTAL_WAIT_SECONDS = EMBEDDING_RATE_LIMIT_MAX_WAIT_SECONDS
# For the tasks of the user file worker. Uploads, published files and file
# deletes share its few threads, so a rate-limited provider must not hold one for
# hours. Long enough to outlast a limit for each minute.
USER_FILE_MAX_PROVIDER_WAIT_SECONDS = 90.0
# The longest single sleep, so that a blocked worker sees a stop signal soon.
_STOP_CHECK_INTERVAL_SECONDS = 5.0


class EmbeddingWaitTimeoutError(Exception):
    """An embedding request waited the full time limit for a rate limit."""


def _retry_wait_seconds(attempt: int) -> float:
    if MULTI_TENANT:
        return (
            _CLOUD_BACKOFF_SCALE_SECONDS
            * 2**attempt
            * random.uniform(1, 1 + _CLOUD_BACKOFF_JITTER_RATIO)
        )
    return _RETRY_INTERVAL_SECONDS + random.uniform(
        -_RETRY_INTERVAL_JITTER_SECONDS, _RETRY_INTERVAL_JITTER_SECONDS
    )


def wait_sleeps(
    reason: str,
    attempt: int,
    started_at: float,
    should_stop: Callable[[], bool] | None,
    max_wait_seconds: float | None = None,
) -> Iterator[float]:
    """Yields the sleeps of retry wait number `attempt` (from 0) for a request
    that started waiting at `started_at` (monotonic). No wait runs past the
    time limit, which `max_wait_seconds` can only lower. Raises
    EmbeddingWaitTimeoutError once the request has waited the time limit, and
    ConnectorStopSignal when `should_stop` turns true."""
    time_limit = _MAX_TOTAL_WAIT_SECONDS
    if max_wait_seconds is not None:
        time_limit = min(time_limit, max_wait_seconds)
    waited = time.monotonic() - started_at
    if waited >= time_limit:
        raise EmbeddingWaitTimeoutError(
            f"{reason}; gave up after waiting {waited:.0f}s"
        )
    wait = min(_retry_wait_seconds(attempt), time_limit - waited)
    logger.info("%s; waiting %.1fs.", reason, wait)
    deadline = time.monotonic() + wait
    while (remaining := deadline - time.monotonic()) > 0:
        if should_stop is not None and should_stop():
            raise ConnectorStopSignal("Stop signal while waiting to embed")
        yield min(remaining, _STOP_CHECK_INTERVAL_SECONDS)


class ProviderWaitLimit:
    """How long all requests of one file together wait for a provider that
    rate-limits them. The time counts from the first refusal after the last
    request that went through, so a large file that makes progress goes on. Once
    the time is over, no request of the file is sent any more. Thread-safe."""

    def __init__(self, max_seconds: float) -> None:
        self.max_seconds = max_seconds
        self._lock = threading.Lock()
        self._refused_since: float | None = None
        self._last_refusal: Exception | None = None

    def refused_since(self) -> float:
        """Call after a refusal. Returns when the wait started (monotonic)."""
        with self._lock:
            if self._refused_since is None:
                self._refused_since = time.monotonic()
            return self._refused_since

    def accepted(self) -> None:
        with self._lock:
            self._refused_since = None

    def end(self, refusal: Exception) -> None:
        with self._lock:
            self._last_refusal = refusal

    def raise_if_ended(self) -> None:
        with self._lock:
            refusal = self._last_refusal
        if refusal is not None:
            raise EmbeddingWaitTimeoutError(
                "The embedding provider rate-limited another request of the file"
            ) from refusal


class EmbeddingWaitTotals:
    """Thread-safe running totals of the time embedding requests spent
    waiting, summed over all threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rate_limit_seconds = 0.0
        self._provider_throttle_seconds = 0.0

    def add_rate_limit_wait(self, seconds: float) -> None:
        with self._lock:
            self._rate_limit_seconds += seconds

    def add_provider_throttle_wait(self, seconds: float) -> None:
        with self._lock:
            self._provider_throttle_seconds += seconds

    def snapshot(self) -> tuple[float, float]:
        """(rate limit wait, provider throttle wait), in seconds."""
        with self._lock:
            return self._rate_limit_seconds, self._provider_throttle_seconds


class EmbeddingRateLimiter:
    """Allows at most `max_requests` embedding requests in any window of
    `period_seconds`, across all workers of the tenant."""

    def __init__(
        self, tenant_id: str, max_requests: int, period_seconds: float
    ) -> None:
        self.max_requests = max_requests
        self.period_seconds = period_seconds
        self.window = RateWindow(
            key=_WINDOW_KEY, limit=max_requests, period_seconds=period_seconds
        )
        # no-direct-redis: allow window shared by Celery docprocessing workers
        self._windows = RedisRateWindows(get_redis_client(tenant_id=tenant_id))

    def acquire(
        self,
        should_stop: Callable[[], bool] | None = None,
        started_at: float | None = None,
        on_wait: Callable[[float], None] | None = None,
    ) -> None:
        """Blocks until this request takes a slot in the window. The time limit
        counts from `started_at` (monotonic), or from now. `on_wait` gets the
        seconds spent waiting, also when the wait ends in an error."""
        start = time.monotonic()
        waited = False
        try:
            for sleep_seconds in self._sleeps(should_stop, started_at or start):
                waited = True
                time.sleep(sleep_seconds)
        finally:
            if waited and on_wait is not None:
                on_wait(time.monotonic() - start)

    async def acquire_async(
        self,
        should_stop: Callable[[], bool] | None = None,
        started_at: float | None = None,
        on_wait: Callable[[float], None] | None = None,
    ) -> None:
        """Blocks until this request takes a slot in the window. The time limit
        counts from `started_at` (monotonic), or from now. `on_wait` gets the
        seconds spent waiting, also when the wait ends in an error."""
        start = time.monotonic()
        waited = False
        try:
            for sleep_seconds in self._sleeps(should_stop, started_at or start):
                waited = True
                await asyncio.sleep(sleep_seconds)
        finally:
            if waited and on_wait is not None:
                on_wait(time.monotonic() - start)

    def try_acquire(self) -> float:
        """Takes a slot and returns 0, or returns the seconds until a slot frees."""
        return self._windows.try_acquire([self.window])

    def full_window_sleeps(
        self,
        attempt: int,
        started_at: float,
        should_stop: Callable[[], bool] | None,
    ) -> Iterator[float]:
        """Yields the sleeps of wait number `attempt` after a full window."""
        return wait_sleeps(
            f"Embedding rate limit of {self.max_requests} requests per "
            f"{self.period_seconds}s is full",
            attempt,
            started_at,
            should_stop,
        )

    def _sleeps(
        self, should_stop: Callable[[], bool] | None, started_at: float
    ) -> Iterator[float]:
        """Yields the sleeps until this request takes a slot."""
        attempt = 0
        while self.try_acquire() > 0:
            yield from self.full_window_sleeps(attempt, started_at, should_stop)
            attempt += 1


def load_embedding_rate_limiter() -> EmbeddingRateLimiter | None:
    """The current tenant's limiter, or None when the admin set no limit."""
    settings = load_settings()
    if settings.embedding_rate_limit_requests is None:
        return None
    return EmbeddingRateLimiter(
        tenant_id=get_current_tenant_id(),
        max_requests=settings.embedding_rate_limit_requests,
        period_seconds=settings.embedding_rate_limit_period_seconds,
    )
