"""Which errors keep a user file in work, in the shapes that the clients raise."""

import ssl
from collections.abc import Callable
from zipfile import BadZipFile

import aiohttp
import httpx
import litellm
import openai
import psycopg2
import pytest
import requests
from botocore.exceptions import ClientError, EndpointConnectionError
from google.auth.exceptions import RefreshError
from google.auth.exceptions import TransportError as GoogleTransportError
from opensearchpy import ConnectionError as OpenSearchConnectionError
from opensearchpy import TransportError
from psycopg2.errors import ReadOnlySqlTransaction
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.exc import IntegrityError, InternalError, OperationalError

from onyx.background.celery.tasks.user_file_processing import transient_errors
from onyx.background.celery.tasks.user_file_processing.transient_errors import (
    is_transient_error,
)
from onyx.connectors.file.connector import FileProcessingError
from onyx.document_index.opensearch.client import (
    OpenSearchByQueryError,
    OpenSearchIndexWriteBlockedError,
    SummarizedBulkIndexError,
)
from onyx.file_store.file_store import S3BackedFileStore
from onyx.natural_language_processing.embedding_rate_limit import (
    EmbeddingWaitTimeoutError,
)
from onyx.natural_language_processing.exceptions import (
    CohereBillingLimitError,
    EmbeddingRequestFailedError,
    EmbeddingRequestRejectedError,
)
from onyx.natural_language_processing.search_nlp_models import AuthenticationError

_REQUEST = httpx.Request("POST", "http://embedder")


@pytest.fixture(autouse=True)
def _s3_file_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        transient_errors,
        "get_default_file_store",
        lambda: S3BackedFileStore(bucket_name="b"),
    )


def _model_server(status: int) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError("model server", response=response)


def _provider(status: int) -> openai.APIStatusError:
    response = httpx.Response(status, request=_REQUEST)
    return openai.APIStatusError("provider", response=response, body=None)


def _no_money() -> openai.RateLimitError:
    body = {"code": "insufficient_quota"}
    response = httpx.Response(429, request=_REQUEST)
    return openai.RateLimitError(
        f"Error code: 429 - {body}", response=response, body=body
    )


def _refused_certificate() -> ssl.SSLCertVerificationError:
    return ssl.SSLCertVerificationError(
        1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"
    )


def _s3(code: str, status: int) -> ClientError:
    return ClientError(
        {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}},  # ty: ignore[invalid-argument-type]
        "GetObject",
    )


def _bulk(status: int) -> SummarizedBulkIndexError:
    return SummarizedBulkIndexError("1 chunk", [{"create": {"status": status}}])


def _wrapped(cause: Exception, wrapper: Exception) -> Exception:
    """`wrapper` as raised from `cause`, inside a pipeline failure."""
    try:
        try:
            raise wrapper from cause
        except Exception as e:
            raise RuntimeError("Indexing pipeline failed") from e
    except RuntimeError as e:
        return e


def _raised_while_handling(
    cause: Exception, raise_error: Callable[[], None]
) -> Exception:
    """Provider errors are raised in an except block, without a `from`."""
    try:
        try:
            raise cause
        except Exception:
            raise_error()
    except Exception as e:
        return e
    raise AssertionError


def _raise_runtime_error() -> None:
    raise RuntimeError("Exception embedding text")


def _raise_authentication_error() -> None:
    raise AuthenticationError(provider="openai")


@pytest.mark.parametrize(
    "error",
    [
        _wrapped(requests.ConnectionError("refused"), httpx.HTTPError("failed")),
        _wrapped(requests.ReadTimeout("slow"), httpx.HTTPError("failed")),
        _wrapped(_model_server(503), httpx.HTTPError("failed")),
        _raised_while_handling(_provider(429), _raise_runtime_error),
        _raised_while_handling(_provider(502), _raise_runtime_error),
        _raised_while_handling(
            openai.APIConnectionError(request=_REQUEST), _raise_runtime_error
        ),
        OpenSearchConnectionError("N/A", "refused", Exception()),
        TransportError(503, "cluster_manager_not_discovered_exception"),
        _bulk(429),
        OpenSearchIndexWriteBlockedError("disk full"),
        RedisConnectionError("refused"),
        OperationalError("select 1", {}, Exception("server closed the connection")),
        _s3("SlowDown", 503),
        FileProcessingError("doc", "image"),
        EndpointConnectionError(endpoint_url="http://minio"),
        _raised_while_handling(_provider(529), _raise_runtime_error),
        litellm.Timeout(message="slow", model="m", llm_provider="azure"),
        litellm.APIConnectionError(message="refused", model="m", llm_provider="azure"),
        _wrapped(aiohttp.ServerDisconnectedError(), EmbeddingRequestFailedError("x")),
        _wrapped(GoogleTransportError("no route"), EmbeddingRequestFailedError("x")),
        _wrapped(RefreshError("503", retryable=True), EmbeddingRequestFailedError("x")),
        OpenSearchByQueryError("delete", [{"status": 404}, {"status": 503}]),
        psycopg2.OperationalError("server closed the connection"),
        psycopg2.InterfaceError("connection already closed"),
        InternalError("insert", {}, ReadOnlySqlTransaction()),
    ],
    ids=lambda error: type(error).__name__,
)
def test_an_error_of_a_service_that_is_down_can_pass(error: Exception) -> None:
    if isinstance(error, FileProcessingError):
        error.__cause__ = EndpointConnectionError(endpoint_url="http://minio")
    if isinstance(error, RuntimeError) and isinstance(
        error.__context__, openai.APIConnectionError
    ):
        error.__context__.__cause__ = httpx.ConnectError("refused")
    assert is_transient_error(error)


@pytest.mark.parametrize(
    "error",
    [
        FileProcessingError("doc", "not a workbook"),
        _wrapped(BadZipFile("not a zip"), FileProcessingError("doc", "broken")),
        ValueError("PDF is encrypted"),
        RuntimeError("Indexing pipeline failed"),
        _raised_while_handling(_provider(401), _raise_authentication_error),
        _raised_while_handling(_provider(403), _raise_authentication_error),
        _raised_while_handling(_provider(400), _raise_runtime_error),
        _wrapped(_model_server(404), httpx.HTTPError("no such model")),
        _wrapped(_provider(429), CohereBillingLimitError("cap")),
        EmbeddingRequestRejectedError("no embeddings"),
        TransportError(400, "mapper_parsing_exception"),
        _bulk(400),
        IntegrityError("insert", {}, Exception("duplicate key")),
        _s3("AccessDenied", 403),
        _s3("NoSuchKey", 404),
        FileNotFoundError("blob"),
        _raised_while_handling(_no_money(), _raise_runtime_error),
        _wrapped(_no_money(), EmbeddingWaitTimeoutError("waited for the rate limit")),
        _wrapped(_refused_certificate(), httpx.ConnectError("connect")),
        requests.exceptions.SSLError(_refused_certificate()),
        _wrapped(RefreshError("invalid_grant"), EmbeddingRequestFailedError("x")),
        OpenSearchByQueryError("delete", [{"status": 400}]),
        InternalError("insert", {}, Exception("current transaction is aborted")),
    ],
    ids=lambda error: type(error).__name__,
)
def test_an_error_of_the_file_or_the_setup_is_final(error: Exception) -> None:
    assert not is_transient_error(error)
