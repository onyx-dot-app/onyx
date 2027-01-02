"""Which errors of an index write say that a service is away, not that the document
is bad."""

from collections.abc import Iterator
from enum import Enum

import aiohttp
import httpx
import requests
from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError
from opensearchpy.exceptions import ConnectionTimeout as OpenSearchReadTimeout
from opensearchpy.exceptions import SSLError as OpenSearchSSLError
from opensearchpy.exceptions import TransportError

# no-direct-redis: allow only reads the error type of a lost Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from urllib3.exceptions import ConnectTimeoutError, MaxRetryError

from onyx.db.utils import is_database_unavailable
from onyx.document_index.opensearch.client import (
    OpenSearchByQueryError,
    OpenSearchIndexWriteBlockedError,
    SummarizedBulkIndexError,
    is_cluster_block_error,
)
from onyx.llm.exceptions import (
    ClassifiedLLMError,
    LLMRateLimitError,
    LLMTimeoutError,
)
from onyx.natural_language_processing.embedding_providers.errors import (
    provider_error_status,
)


class ServiceOutage(str, Enum):
    # No connection opened, or the index refuses every write. No document causes this.
    UNREACHABLE = "unreachable"
    # The service answered that it is down or overloaded, or dropped the connection.
    # One document can cause this, for example one that is too large for the service.
    BUSY = "busy"


_GATEWAY_STATUSES = frozenset({502, 503, 504})
# An embedding provider's 429 is not here: the embedding rate limiter waits for it.
_OPENSEARCH_BUSY_STATUSES = _GATEWAY_STATUSES | {429}

# Contextual RAG puts an LLM call in the pipeline. LLM providers answer 503 to single
# requests in normal operation, so their errors say nothing about the other documents.
_LLM_ERRORS = (ClassifiedLLMError, LLMRateLimitError, LLMTimeoutError)


def _opensearch_outage(error: BaseException) -> ServiceOutage | None:
    if isinstance(
        error, OpenSearchIndexWriteBlockedError | OpenSearchSSLError
    ) or is_cluster_block_error(error):
        return ServiceOutage.UNREACHABLE
    if isinstance(error, OpenSearchReadTimeout):
        return None
    if isinstance(error, OpenSearchConnectionError):
        if isinstance(error.info, ConnectTimeoutError):
            return ServiceOutage.UNREACHABLE
        return ServiceOutage.BUSY

    statuses: set[object] = set()
    if isinstance(error, TransportError):
        statuses = {error.status_code}
    elif isinstance(error, SummarizedBulkIndexError):
        statuses = {
            result.get("status") for item in error.errors for result in item.values()
        }
    elif isinstance(error, OpenSearchByQueryError):
        statuses = error.statuses
    return (
        None if statuses.isdisjoint(_OPENSEARCH_BUSY_STATUSES) else ServiceOutage.BUSY
    )


def _http_outage(error: BaseException) -> ServiceOutage | None:
    if isinstance(
        error,
        httpx.ConnectError
        | httpx.ConnectTimeout
        | aiohttp.ClientConnectorError
        | requests.exceptions.SSLError
        | requests.ConnectTimeout,
    ):
        return ServiceOutage.UNREACHABLE
    if isinstance(error, requests.ConnectionError):
        # Requests makes no retry of its own, so this wraps a connection that did
        # not open. A dropped connection is a plain protocol error.
        if error.args and isinstance(error.args[0], MaxRetryError):
            return ServiceOutage.UNREACHABLE
        return ServiceOutage.BUSY
    if isinstance(
        error,
        httpx.NetworkError
        | httpx.RemoteProtocolError
        | aiohttp.ServerDisconnectedError,
    ):
        return ServiceOutage.BUSY

    if isinstance(error, requests.HTTPError) and error.response is not None:
        status = error.response.status_code
    else:
        status = provider_error_status(error)
    return ServiceOutage.BUSY if status in _GATEWAY_STATUSES else None


def _error_chain(error: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )


def get_service_outage(error: BaseException) -> ServiceOutage | None:
    """The outage of OpenSearch, the embedding service, Postgres or Redis behind
    ``error``, or None. Clients wrap errors, so the first error of the chain that tells
    decides.

    A read timeout is no outage: the service took the work and was slow. One heavy
    document can cause it, and a repeat adds load to a slow service. A deadlock or a
    lock timeout is none either, because the database answers other documents."""
    for link in _error_chain(error):
        if isinstance(link, _LLM_ERRORS):
            return None
        if outage := _opensearch_outage(link) or _http_outage(link):
            return outage
        if isinstance(link, RedisConnectionError) or is_database_unavailable(link):
            return ServiceOutage.BUSY
    return None
