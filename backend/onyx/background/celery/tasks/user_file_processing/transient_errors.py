"""Which errors of a user file pickup can pass on their own."""

import psycopg2
import requests
from opensearchpy import ConnectionError as OpenSearchConnectionError
from opensearchpy import TransportError
from psycopg2.errors import ReadOnlySqlTransaction
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ReadOnlyError as RedisReadOnlyError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

from onyx.cache.interface import CacheLockAcquisitionError
from onyx.document_index.opensearch.client import (
    OpenSearchByQueryError,
    OpenSearchIndexWriteBlockedError,
    SummarizedBulkIndexError,
)
from onyx.file_store.file_store import get_default_file_store
from onyx.natural_language_processing.embedding_providers.errors import (
    is_provider_connection_error,
    is_quota_error,
    is_rate_limit_error,
    provider_error_status,
)
from onyx.natural_language_processing.embedding_rate_limit import (
    EmbeddingWaitTimeoutError,
)
from onyx.natural_language_processing.exceptions import (
    CohereBillingLimitError,
    EmbeddingRequestRejectedError,
)

# 520 to 524 and 529 come from proxies and providers that are overloaded.
_TRANSIENT_STATUSES = frozenset(
    {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 529}
)

_TRANSIENT_ERRORS = (
    # Also the base of ConnectionRefusedError and ConnectionResetError.
    ConnectionError,
    TimeoutError,
    requests.ConnectionError,
    requests.Timeout,
    requests.exceptions.ChunkedEncodingError,
    OpenSearchConnectionError,
    # The disk of the index is full. An administrator can free space.
    OpenSearchIndexWriteBlockedError,
    RedisConnectionError,
    RedisReadOnlyError,
    RedisTimeoutError,
    # No connection, a lock or a statement timeout, a shutdown.
    OperationalError,
    InterfaceError,
    SQLAlchemyTimeoutError,
    # The Postgres file store uses the driver without SQLAlchemy.
    psycopg2.OperationalError,
    psycopg2.InterfaceError,
    # The database is still read-only after a failover.
    ReadOnlySqlTransaction,
    CacheLockAcquisitionError,
    EmbeddingWaitTimeoutError,
)

_FINAL_ERRORS = (CohereBillingLimitError, EmbeddingRequestRejectedError)


def _http_status(error: BaseException) -> int | None:
    if isinstance(error, requests.HTTPError) and error.response is not None:
        return error.response.status_code
    if isinstance(error, TransportError) and isinstance(error.status_code, int):
        return error.status_code
    return provider_error_status(error)


def _is_final(error: BaseException) -> bool:
    return (
        isinstance(error, _FINAL_ERRORS)
        or is_quota_error(error)
        # Clients report a refused certificate as a connection error.
        or "CERTIFICATE_VERIFY_FAILED" in str(error)
    )


def _verdict(error: BaseException) -> bool | None:
    """None when the error itself does not tell."""
    if (
        isinstance(error, _TRANSIENT_ERRORS)
        or is_provider_connection_error(error)
        or is_rate_limit_error(error)
    ):
        return True
    if isinstance(error, SummarizedBulkIndexError):
        return any(
            result.get("status") in _TRANSIENT_STATUSES
            for item in error.errors
            for result in item.values()
        )
    if isinstance(error, OpenSearchByQueryError):
        return not _TRANSIENT_STATUSES.isdisjoint(error.statuses)
    if isinstance(error, DBAPIError) and (
        error.connection_invalidated or isinstance(error.orig, _TRANSIENT_ERRORS)
    ):
        return True
    status = _http_status(error)
    if status is not None:
        return status in _TRANSIENT_STATUSES
    if isinstance(error, Exception) and get_default_file_store().is_transient_error(
        error
    ):
        return True
    return None


def is_transient_error(error: BaseException) -> bool:
    """Whether a later pickup of the same file can succeed: a service did not
    answer, or answered that it is overloaded or down. Any other error is final,
    for example a broken file or a refused key.

    Clients wrap errors, so the first error of the chain that tells decides. A
    refused certificate or a used-up quota decides anywhere in the chain, because
    the errors around it look like a lost connection or a rate limit."""
    chain: list[BaseException] = []
    current: BaseException | None = error
    while current is not None and current not in chain:
        chain.append(current)
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )
    if any(_is_final(link) for link in chain):
        return False
    return next(
        (verdict for link in chain if (verdict := _verdict(link)) is not None), False
    )
