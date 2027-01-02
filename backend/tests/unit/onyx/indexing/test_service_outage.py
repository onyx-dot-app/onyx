"""Each case takes the error from the real client, so a library that changes its error
types breaks the test and not the indexing."""

import socket
from collections.abc import Callable, Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread

import httpx
import openai
import psycopg2
import pytest
import redis
import requests
from opensearchpy import OpenSearch
from opensearchpy.exceptions import TransportError
from opensearchpy.helpers import BulkIndexError
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from onyx.document_index.opensearch.client import (
    OpenSearchByQueryError,
    OpenSearchIndexWriteBlockedError,
    SummarizedBulkIndexError,
)
from onyx.indexing.service_outage import ServiceOutage, get_service_outage
from onyx.llm.exceptions import ClassifiedLLMError
from onyx.natural_language_processing.embedding_rate_limit import (
    EmbeddingWaitTimeoutError,
)
from onyx.natural_language_processing.search_nlp_models import EmbeddingModel
from shared_configs.enums import EmbedTextType
from shared_configs.model_server_models import EmbedRequest

_UNREACHABLE = ServiceOutage.UNREACHABLE
_BUSY = ServiceOutage.BUSY
_TIMEOUT_S = 0.3


@contextmanager
def _server(answer: int | str) -> Generator[str, None, None]:
    """A server that answers with a status, drops the connection or never answers."""
    release = Event()

    class _Handler(BaseHTTPRequestHandler):
        def _handle(self) -> None:
            if answer == "hang":
                release.wait(10)
            elif isinstance(answer, int):
                self.send_response(answer)
                self.send_header("content-length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
            self.close_connection = True

        do_GET = do_POST = _handle

        def log_message(self, format: str, *args: object) -> None: ...

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join()


@contextmanager
def _refusing() -> Generator[str, None, None]:
    with socket.socket() as held:
        # Bound and not listening: no other program can take the port.
        held.bind(("127.0.0.1", 0))
        yield f"http://127.0.0.1:{held.getsockname()[1]}"


def _with_requests(url: str) -> None:
    requests.post(url, json={}, timeout=_TIMEOUT_S).raise_for_status()


def _with_httpx(url: str) -> None:
    httpx.post(url, json={}, timeout=_TIMEOUT_S).raise_for_status()


def _with_opensearch(url: str) -> None:
    OpenSearch(url, timeout=_TIMEOUT_S, max_retries=0).info()


def _with_openai(url: str) -> None:
    openai.OpenAI(
        api_key="test", base_url=url, timeout=_TIMEOUT_S, max_retries=0
    ).embeddings.create(model="test", input="text")


def _error_of(call: Callable[[], object]) -> Exception:
    with pytest.raises(Exception) as caught:
        call()
    return caught.value


@pytest.mark.parametrize(
    "client", [_with_requests, _with_httpx, _with_opensearch, _with_openai]
)
def test_http_clients(client: Callable[[str], None]) -> None:
    def outage(url: str) -> ServiceOutage | None:
        return get_service_outage(_error_of(lambda: client(url)))

    with _refusing() as url:
        assert outage(url) == _UNREACHABLE
    assert outage("http://no-such-host.invalid") == _UNREACHABLE
    with _server("drop") as url:
        assert outage(url) == _BUSY
    # A slow answer can be the fault of one heavy document.
    with _server("hang") as url:
        assert outage(url) is None
    for status in (502, 503, 504):
        with _server(status) as url:
            assert outage(url) == _BUSY
    for status in (400, 401, 404, 413, 500):
        with _server(status) as url:
            assert outage(url) is None
    with _server(429) as url:
        assert outage(url) == (_BUSY if client is _with_opensearch else None)


def test_model_server_errors_stay_visible_through_the_wrapper() -> None:
    request = EmbedRequest.model_construct(
        texts=["text"], text_type=EmbedTextType.QUERY
    )
    model = EmbeddingModel.__new__(EmbeddingModel)
    for answer, expected in (("drop", _BUSY), (503, _BUSY), (500, None)):
        with _server(answer) as url:
            model.embed_server_endpoint = url
            error = _error_of(lambda: model._make_model_server_request(request))
        assert get_service_outage(error) == expected
    with _refusing() as url:
        model.embed_server_endpoint = url
        error = _error_of(lambda: model._make_model_server_request(request))
    assert get_service_outage(error) == _UNREACHABLE


def test_database_errors() -> None:
    def connect() -> None:
        with _refusing() as url:
            psycopg2.connect(url.replace("http", "postgresql"), connect_timeout=1)

    refused = OperationalError("SELECT 1", None, _error_of(connect))
    assert get_service_outage(refused) == _BUSY
    assert get_service_outage(PoolTimeoutError("QueuePool limit")) == _BUSY
    lost = DBAPIError("SELECT 1", None, psycopg2.InterfaceError("closed"))
    assert get_service_outage(lost) == _BUSY


def test_redis_that_refuses() -> None:
    with _refusing() as url:
        client = redis.Redis.from_url(url.replace("http", "redis"))
        assert get_service_outage(_error_of(lambda: client.get("key"))) == _BUSY


@pytest.mark.parametrize(
    "error, expected",
    [
        (OpenSearchIndexWriteBlockedError("blocked"), _UNREACHABLE),
        # The cluster has no manager node.
        (TransportError(503, "cluster_block_exception", {}), _UNREACHABLE),
        (
            SummarizedBulkIndexError("bulk", [{"index": {"status": 429}}]),
            _BUSY,
        ),
        (SummarizedBulkIndexError("bulk", [{"index": {"status": 400}}]), None),
        (BulkIndexError("bulk", []), None),
        (OpenSearchByQueryError("by query", [{"status": 503}]), _BUSY),
        (OpenSearchByQueryError("by query", [{"status": 409}]), None),
        (EmbeddingWaitTimeoutError("waited"), None),
        (ValueError("bad document"), None),
    ],
)
def test_own_errors(error: Exception, expected: ServiceOutage | None) -> None:
    assert get_service_outage(error) == expected


def test_an_llm_error_is_no_outage() -> None:
    """Contextual RAG calls an LLM in the same pipeline."""
    with _refusing() as url:
        cause = _error_of(lambda: _with_openai(url))
    error = ClassifiedLLMError(
        client_error_msg="away", error_code="CONNECTION_ERROR", is_retryable=True
    )
    error.__cause__ = cause
    assert get_service_outage(error) is None
