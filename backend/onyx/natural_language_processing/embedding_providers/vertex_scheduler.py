import asyncio
import random
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import partial
from typing import TypeVar

from pydantic import BaseModel, ConfigDict

from onyx.connectors.models import ConnectorStopSignal
from onyx.natural_language_processing.embedding_providers.errors import (
    is_rate_limit_error,
)
from onyx.natural_language_processing.embedding_request_policy import (
    EmbeddingRequestPolicy,
)
from onyx.utils.adaptive_semaphore import AdaptiveSemaphore
from shared_configs.configs import (
    VERTEXAI_EMBEDDING_INITIAL_CONCURRENCY,
    VERTEXAI_EMBEDDING_MAX_CONCURRENCY,
)

_T = TypeVar("_T")

_TRANSIENT_STATUSES: frozenset[int] = frozenset({500, 502, 503, 504})


class VertexRetrySettings(BaseModel):
    model_config = ConfigDict(frozen=True)

    stop_check_interval_seconds: float = 5.0
    backoff_base_seconds: float = 0.25
    backoff_max_seconds: float = 16.0
    # After this, the request policy takes over the rate limit with its own,
    # longer schedule.
    rate_limit_retry_budget_seconds: float = 60.0
    transient_error_tries: int = 3

    def backoff(self, attempt: int) -> float:
        ceiling = min(self.backoff_max_seconds, self.backoff_base_seconds * 2**attempt)
        return ceiling / 2 + random.uniform(0, ceiling / 2)


def is_transient_vertex_error(error: BaseException) -> bool:
    import aiohttp
    from google.genai import errors as genai_errors

    # Timeouts are not transient: each one already waited the full timeout.
    # Some aiohttp timeouts are connection errors too.
    if isinstance(error, TimeoutError):
        return False
    if isinstance(error, genai_errors.ServerError):
        return error.code in _TRANSIENT_STATUSES
    return isinstance(error, aiohttp.ClientConnectionError)


class _SlotRetries:
    """Resends happen inside the model slot: a free slot would go to a new
    request that the provider refuses too."""

    def __init__(
        self, settings: VertexRetrySettings, policy: EmbeddingRequestPolicy
    ) -> None:
        self._settings = settings
        self._policy = policy
        self._indexing = policy.block_on_provider_rate_limit
        # A configured rate limiter must see every request.
        self._retries_rate_limits = self._indexing and policy.rate_limiter is None
        self._rate_limit_deadline = (
            time.monotonic() + settings.rate_limit_retry_budget_seconds
        )
        self._rate_limits = 0
        self._transient_failures = 0

    def wait_before_resend(
        self, error: Exception, limit: AdaptiveSemaphore
    ) -> float | None:
        if is_rate_limit_error(error):
            limit.record_rate_limit()
            return self._rate_limit_wait()
        if self._indexing and is_transient_vertex_error(error):
            return self._transient_error_wait()
        return None

    def _rate_limit_wait(self) -> float | None:
        if (
            not self._retries_rate_limits
            or time.monotonic() >= self._rate_limit_deadline
        ):
            return None
        file_limit = self._policy.provider_wait_limit
        if (
            file_limit is not None
            and time.monotonic() - file_limit.refused_since() >= file_limit.max_seconds
        ):
            return None
        wait = self._settings.backoff(self._rate_limits)
        self._rate_limits += 1
        if self._policy.wait_totals is not None:
            self._policy.wait_totals.add_provider_throttle_wait(wait)
        return wait

    def _transient_error_wait(self) -> float | None:
        self._transient_failures += 1
        if self._transient_failures >= self._settings.transient_error_tries:
            return None
        return self._settings.backoff(self._transient_failures - 1)


class _WaitClock:
    """When a request started to wait for the rate limit, less the time it
    waited for a process slot."""

    def __init__(self) -> None:
        self.started_at = time.monotonic()

    def exclude_since(self, since: float) -> None:
        self.started_at += time.monotonic() - since


class _ModelSlot:
    """A request's slot in its model limit. The request leaves it while the
    configured rate limit is full, so a project that waits for its own limit
    does not hold up the other requests for the model, such as searches."""

    def __init__(
        self, limit: AdaptiveSemaphore, acquire: Callable[[], Awaitable[None]]
    ) -> None:
        self.limit = limit
        self._acquire = acquire
        self._held = False

    async def acquire(self) -> None:
        await self._acquire()
        self._held = True

    def release(self) -> None:
        if self._held:
            self._held = False
            self.limit.release()


class VertexRequestScheduler:
    def __init__(
        self,
        *,
        max_concurrency: int,
        initial_concurrency: int,
        settings: VertexRetrySettings | None = None,
    ) -> None:
        self._max_concurrency = max_concurrency
        self._initial_concurrency = min(initial_concurrency, max_concurrency)
        self._settings = settings or VertexRetrySettings()
        self._process_limit = AdaptiveSemaphore(
            initial=max_concurrency, minimum=max_concurrency, maximum=max_concurrency
        )
        self._model_limits: dict[str, AdaptiveSemaphore] = {}
        self._lock = threading.Lock()

    @property
    def process_limit(self) -> AdaptiveSemaphore:
        return self._process_limit

    def model_limit(self, project_location_model: str) -> AdaptiveSemaphore:
        # Vertex counts quota per project and base model.
        with self._lock:
            limit = self._model_limits.get(project_location_model)
            if limit is None:
                limit = AdaptiveSemaphore(
                    initial=self._initial_concurrency,
                    minimum=1,
                    maximum=self._max_concurrency,
                )
                self._model_limits[project_location_model] = limit
            return limit

    async def send(
        self,
        project_location_model: str,
        request: Callable[[], Awaitable[_T]],
        policy: EmbeddingRequestPolicy,
    ) -> _T:
        limit = self.model_limit(project_location_model)
        model_slot = _ModelSlot(
            limit, partial(self._acquire_unless_stopped, limit, policy.should_stop)
        )
        # Outside the policy, so its wait limit does not count the slot wait.
        await model_slot.acquire()
        try:
            clock = _WaitClock()
            return await policy.send_async(
                partial(self._send_in_slot, request, model_slot, policy, clock),
                takes_rate_limit=False,
            )
        finally:
            model_slot.release()

    @asynccontextmanager
    async def _slot(
        self,
        limit: AdaptiveSemaphore,
        should_stop: Callable[[], bool] | None,
    ) -> AsyncIterator[None]:
        await self._acquire_unless_stopped(limit, should_stop)
        try:
            yield
        finally:
            limit.release()

    async def _acquire_unless_stopped(
        self,
        limit: AdaptiveSemaphore,
        should_stop: Callable[[], bool] | None,
    ) -> None:
        while True:
            try:
                await asyncio.wait_for(
                    limit.acquire(),
                    timeout=self._settings.stop_check_interval_seconds,
                )
                return
            except TimeoutError:
                if should_stop is not None and should_stop():
                    raise ConnectorStopSignal(
                        "Stop signal while waiting to embed"
                    ) from None

    async def _send_in_slot(
        self,
        request: Callable[[], Awaitable[_T]],
        model_slot: _ModelSlot,
        policy: EmbeddingRequestPolicy,
        clock: _WaitClock,
    ) -> _T:
        """Runs in the model slot, which a provider backoff keeps. Only a
        request in flight holds a process slot, so a project that waits or
        backs off takes no process capacity from the other projects."""
        limit = model_slot.limit
        retries = _SlotRetries(self._settings, policy)
        while True:
            try:
                result = await self._send_with_permit(
                    request, model_slot, policy, clock
                )
            except Exception as e:
                wait = retries.wait_before_resend(e, limit)
                if wait is None:
                    raise
                if policy.should_stop is not None and policy.should_stop():
                    raise ConnectorStopSignal(
                        "Stop signal while waiting to embed"
                    ) from e
                await asyncio.sleep(wait)
                continue
            limit.record_success()
            return result

    async def _send_with_permit(
        self,
        request: Callable[[], Awaitable[_T]],
        model_slot: _ModelSlot,
        policy: EmbeddingRequestPolicy,
        clock: _WaitClock,
    ) -> _T:
        """Takes the configured rate limit only while it holds a process slot,
        so each permit goes to a request that is sent at once. A permit taken
        before a slot wait could age out of its window, and the queued
        requests could then exceed the limit together. A full window is
        waited out with no slot."""
        full_window_waits = 0
        while True:
            slot_wait_started = time.monotonic()
            async with self._slot(self._process_limit, policy.should_stop):
                clock.exclude_since(slot_wait_started)
                if policy.try_take_rate_limit():
                    return await request()
            model_slot.release()
            await policy.wait_for_full_rate_limit_async(
                full_window_waits, clock.started_at
            )
            slot_wait_started = time.monotonic()
            await model_slot.acquire()
            clock.exclude_since(slot_wait_started)
            full_window_waits += 1


VERTEX_SCHEDULER = VertexRequestScheduler(
    max_concurrency=VERTEXAI_EMBEDDING_MAX_CONCURRENCY,
    initial_concurrency=VERTEXAI_EMBEDDING_INITIAL_CONCURRENCY,
)
