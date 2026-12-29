"""How many contextual-RAG calls a worker sends at once, and how it waits out a rate limit."""

import threading
import time
from collections.abc import Callable
from functools import lru_cache

from onyx.configs.app_configs import CELERY_WORKER_DOCPROCESSING_CONCURRENCY
from onyx.llm.exceptions import LLMRateLimitError
from onyx.llm.multi_llm import is_quota_error, rate_limit_backoff_s
from onyx.utils.logger import setup_logger

logger = setup_logger()

# The calls that all batches of a worker process send at once for documents that
# they enrich side by side. Six batches of ordinary documents (seven chunks each)
# already sent this many when a batch enriched one document after the other.
MAX_SIDE_BY_SIDE_CALLS = 42
# After a rate limit, batches enrich one document after the other for this long.
ONE_BY_ONE_AFTER_RATE_LIMIT_S = 300.0
# Longer than the one-minute window that providers count requests in.
MAX_RATE_LIMIT_WAIT_S = 120.0


class ContextualRagCalls:
    """The state that all batches of a worker process share for one model. A
    rate limit of one batch slows down the others."""

    def __init__(self, batches_at_once: int) -> None:
        self._calls_per_batch = max(
            1, MAX_SIDE_BY_SIDE_CALLS // max(1, batches_at_once)
        )
        self._lock = threading.Lock()
        self._one_by_one_until = float("-inf")
        self._refused_since: float | None = None

    def calls_per_batch(self) -> int:
        """The calls that one batch may send at once for several documents. With
        1, the batch enriches one document after the other."""
        with self._lock:
            if time.monotonic() < self._one_by_one_until:
                return 1
            return self._calls_per_batch

    def send[T](self, call: Callable[[], T]) -> T:
        """Runs ``call``, and again after a wait when the provider refuses it for
        its rate limit. Raises once this call waited, or the provider refused
        every call, for ``MAX_RATE_LIMIT_WAIT_S``."""
        first_try = time.monotonic()
        attempt = 0
        while True:
            try:
                result = call()
            except LLMRateLimitError as error:
                delay = rate_limit_backoff_s(error, attempt)
                give_up_at = self._record_refusal(first_try) + MAX_RATE_LIMIT_WAIT_S
                if is_quota_error(error) or time.monotonic() + delay > give_up_at:
                    raise
            else:
                with self._lock:
                    self._refused_since = None
                return result
            time.sleep(delay)
            attempt += 1

    def _record_refusal(self, first_try: float) -> float:
        """Returns the start of the wait that ``MAX_RATE_LIMIT_WAIT_S`` limits."""
        now = time.monotonic()
        with self._lock:
            if now >= self._one_by_one_until:
                # The last refusal is long ago, so this one starts a new wait.
                self._refused_since = None
                logger.warning(
                    "Contextual RAG reached the model's rate limit. Documents are "
                    "enriched one after the other for %s seconds.",
                    ONE_BY_ONE_AFTER_RATE_LIMIT_S,
                )
            self._one_by_one_until = now + ONE_BY_ONE_AFTER_RATE_LIMIT_S
            if self._refused_since is None:
                self._refused_since = now
            return min(first_try, self._refused_since)


@lru_cache(maxsize=32)
def contextual_rag_calls(
    model_configuration_id: int | None,  # noqa: ARG001
) -> ContextualRagCalls:
    """Two models work at the same time while a re-index to another model runs.
    A batch's share of the calls is fixed, so the worker's limit still holds."""
    return ContextualRagCalls(CELERY_WORKER_DOCPROCESSING_CONCURRENCY)
