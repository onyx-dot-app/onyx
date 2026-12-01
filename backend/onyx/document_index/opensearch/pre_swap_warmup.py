"""Loads the new index into memory before the swap on single-tenant deployments.

The port's writes leave the page cache holding whatever was written last, and
`index.store.preload` does not help: it runs only when shards open, and AWS managed
domains drop it. Until searches read the vector and graph files, vector search on the
new index reads them from disk and takes seconds. The swap gate sends
WARM_INDEX_BEFORE_SWAP once and holds the swap until it finishes.
"""

import math
import random
import statistics
import time

from onyx.cache.factory import get_cache_backend
from onyx.configs.app_configs import (
    PRE_SWAP_WARMUP_MAX_QUERIES,
    PRE_SWAP_WARMUP_MAX_SECONDS,
    PRE_SWAP_WARMUP_TARGET_MS,
)
from onyx.configs.constants import (
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.db.enums import VectorQuantization
from onyx.db.models import SearchSettings
from onyx.document_index.opensearch.client import OpenSearchIndexClient
from onyx.document_index.opensearch.constants import (
    DEFAULT_NUM_HYBRID_SUBQUERY_CANDIDATES,
    OpenSearchSearchType,
)
from onyx.document_index.opensearch.search import DocumentQuery
from onyx.utils.logger import setup_logger
from onyx.utils.retry_wrapper import retry_builder
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()

_BATCH_SIZE = 25
_DONE = "done"
_IN_FLIGHT = "in_flight"
# A task not started within this is dropped, and the gate sends a new one after
# _IN_FLIGHT_TTL_S.
_TASK_EXPIRES_S = 300
# Covers the latest start plus a full run and one slow last query, so the gate does
# not send a second task while one is still running.
_IN_FLIGHT_TTL_S = _TASK_EXPIRES_S + PRE_SWAP_WARMUP_MAX_SECONDS + 120
_DONE_TTL_S = 7 * 24 * 60 * 60


def pre_swap_warmup_key(search_settings_id: int) -> str:
    return f"pre_swap_warmup:{search_settings_id}"


# The writes that release the gate retry, because a failed one holds the swap
# until the in-flight key expires.
_retry_gate_write = retry_builder(tries=5, delay=1, backoff=2)


@_retry_gate_write
def mark_pre_swap_warmup_done(search_settings_id: int) -> None:
    """Releases the swap gate for these search settings."""
    get_cache_backend().set(
        pre_swap_warmup_key(search_settings_id), _DONE, ex=_DONE_TTL_S
    )


@_retry_gate_write
def _release_claim(search_settings_id: int) -> None:
    get_cache_backend().delete(pre_swap_warmup_key(search_settings_id))


def pre_swap_warmup_finished(search_settings: SearchSettings) -> bool:
    """The swap gate's warm-up step.

    Returns True when the warm-up does not apply or has finished. Otherwise sends
    the warm-up task, unless one is already in flight, and returns False.
    """
    if MULTI_TENANT or PRE_SWAP_WARMUP_MAX_QUERIES == 0:
        return True

    cache = get_cache_backend()
    key = pre_swap_warmup_key(search_settings.id)
    if cache.get(key) == _DONE.encode():
        return True
    if not cache.set_if_absent(key, _IN_FLIGHT, ex=_IN_FLIGHT_TTL_S):
        return False

    # Lazy: the swap gate also runs at API startup, outside a Celery worker.
    from onyx.background.celery.versioned_apps.client import app as client_app

    try:
        # The port queue: its worker is free once every port has finished.
        client_app.send_task(
            OnyxCeleryTask.WARM_INDEX_BEFORE_SWAP,
            # No tenant_id: the warm-up runs only on single-tenant deployments,
            # where the task wrapper's default tenant is the only one.
            kwargs={"search_settings_id": search_settings.id},
            queue=OnyxCeleryQueues.PORT,
            priority=OnyxCeleryPriority.HIGHEST,
            expires=_TASK_EXPIRES_S,
        )
    except Exception:
        logger.exception(
            "Could not send the pre-swap warm-up for index %s; retrying next tick.",
            search_settings.index_name,
        )
        _release_claim(search_settings.id)
        return False

    logger.info(
        "Swap held: warming index %s before the swap.", search_settings.index_name
    )
    return False


def _random_unit_vector(dimension: int) -> list[float]:
    vector = [random.gauss(0.0, 1.0) for _ in range(dimension)]
    norm = math.sqrt(sum(value * value for value in vector))
    return [value / norm for value in vector]


def warm_index_before_swap(
    search_settings_id: int,
    index_name: str,
    embedding_dim: int,
    vector_quantization: VectorQuantization,
) -> None:
    """Runs vector queries on the index in batches until a batch's median latency
    is at or under the target, or a limit is reached.

    Marks the warm-up finished on every outcome, errors included, so it never
    holds the swap for longer than one run.
    """
    started = time.monotonic()
    queries = 0
    batch_median_ms: float | None = None
    try:
        with OpenSearchIndexClient(index_name=index_name) as client:
            while queries < PRE_SWAP_WARMUP_MAX_QUERIES:
                latencies_ms: list[float] = []
                while (
                    len(latencies_ms) < _BATCH_SIZE
                    and queries < PRE_SWAP_WARMUP_MAX_QUERIES
                    and time.monotonic() - started < PRE_SWAP_WARMUP_MAX_SECONDS
                ):
                    body = DocumentQuery.get_pre_swap_warmup_query(
                        _random_unit_vector(embedding_dim),
                        DEFAULT_NUM_HYBRID_SUBQUERY_CANDIDATES,
                        vector_quantization,
                    )
                    query_started = time.monotonic()
                    client.search_for_chunk_keys(
                        body,
                        search_pipeline_id=None,
                        search_type=OpenSearchSearchType.PRE_SWAP_WARMUP,
                    )
                    latencies_ms.append((time.monotonic() - query_started) * 1000)
                    queries += 1
                if not latencies_ms:
                    break
                batch_median_ms = statistics.median(latencies_ms)
                logger.info(
                    "Pre-swap warm-up of %s: %d queries, batch median %.0f ms.",
                    index_name,
                    queries,
                    batch_median_ms,
                )
                if batch_median_ms <= PRE_SWAP_WARMUP_TARGET_MS:
                    break
    except Exception:
        logger.exception(
            "Pre-swap warm-up of %s failed; releasing the swap.", index_name
        )
    finally:
        mark_pre_swap_warmup_done(search_settings_id)
        logger.info(
            "Pre-swap warm-up of %s finished: %d queries in %.0f s, last batch median %s ms.",
            index_name,
            queries,
            time.monotonic() - started,
            "n/a" if batch_median_ms is None else f"{batch_median_ms:.0f}",
        )
