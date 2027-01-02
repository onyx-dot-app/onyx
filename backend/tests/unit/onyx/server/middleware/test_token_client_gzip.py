"""Which responses the API compresses, and for whom."""

import gzip
import json
from collections.abc import Iterator

import pytest
from fastapi import FastAPI, Response
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.testclient import TestClient

from onyx.main import get_application
from onyx.server.middleware.token_client_gzip import TokenClientGZipMiddleware

_LARGE = {"documents": ["a saved search result"] * 2000}
_PROGRAM = {
    "Authorization": "Bearer token",
    "Accept-Encoding": "gzip",
    "User-Agent": "okhttp/4.12.0",
}


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.add_middleware(TokenClientGZipMiddleware)
    body = json.dumps(_LARGE).encode()

    @app.api_route("/large", methods=["GET", "HEAD"])
    def large() -> Response:
        return JSONResponse(_LARGE, headers={"Vary": "Origin"})

    @app.get("/small")
    def small() -> Response:
        return JSONResponse({"ok": True})

    @app.get("/error")
    def error() -> Response:
        return JSONResponse(_LARGE, status_code=400)

    @app.get("/with-header")
    def with_header(name: str, value: str) -> Response:
        return JSONResponse(_LARGE, headers={name: value})

    @app.get("/stream")
    def stream(media_type: str, sized: bool = False) -> Response:
        def chunks() -> Iterator[bytes]:
            yield body
            yield body

        length = {"Content-Length": str(2 * len(body))} if sized else None
        return StreamingResponse(chunks(), media_type=media_type, headers=length)

    @app.get("/text")
    def text() -> Response:
        return Response(body, media_type="text/csv")

    return TestClient(app)


def _raw(client: TestClient, url: str, headers: dict[str, str]) -> tuple[bytes, dict]:
    with client.stream("GET", url, headers=headers) as response:
        return b"".join(response.iter_raw()), dict(response.headers)


@pytest.mark.parametrize("path", ["/large", "/error"])
def test_compresses_large_json_for_a_program_with_a_token(
    client: TestClient, path: str
) -> None:
    body, headers = _raw(client, path, _PROGRAM)

    assert headers["content-encoding"] == "gzip"
    assert int(headers["content-length"]) == len(body)
    assert "Accept-Encoding" in headers["vary"]
    assert json.loads(gzip.decompress(body)) == _LARGE


def test_keeps_an_existing_vary_header(client: TestClient) -> None:
    _, headers = _raw(client, "/large", _PROGRAM)

    assert headers["vary"] == "Origin, Accept-Encoding"


@pytest.mark.parametrize(
    "accept_encoding",
    ["zstd, br, gzip", "GZIP", "br;q=1.0, gzip; q=0.5", "gzip;q=0.01"],
)
def test_reads_the_list_of_accepted_encodings(
    client: TestClient, accept_encoding: str
) -> None:
    _, headers = _raw(
        client, "/large", {**_PROGRAM, "Accept-Encoding": accept_encoding}
    )

    assert headers["content-encoding"] == "gzip"


@pytest.mark.parametrize(
    "changed",
    [
        pytest.param({"Authorization": ""}, id="no-credential"),
        pytest.param({"Authorization": "", "Cookie": "session=x"}, id="cookie"),
        pytest.param({"Authorization": "Basic abc"}, id="basic"),
        pytest.param({"Accept-Encoding": "identity"}, id="no-gzip-support"),
        pytest.param({"Accept-Encoding": "gzip;q=0, identity"}, id="refuses-gzip"),
        pytest.param({"Accept-Encoding": "br, gzip; q=0.000"}, id="refuses-gzip-long"),
        pytest.param({"Accept-Encoding": "gzip;\tq=0"}, id="refuses-gzip-tab"),
        pytest.param({"Sec-Fetch-Site": "cross-site"}, id="browser"),
        pytest.param(
            {"Sec-Fetch-Site": "none", "Cookie": "session=x"},
            id="browser-with-cookie-behind-a-proxy-that-adds-a-token",
        ),
        pytest.param(
            {"User-Agent": "Mozilla/5.0 (Macintosh) Version/16.3 Safari/605.1.15"},
            id="browser-without-sec-fetch",
        ),
    ],
)
def test_other_requests_get_plain_json(
    client: TestClient, changed: dict[str, str]
) -> None:
    body, headers = _raw(client, "/large", {**_PROGRAM, **changed})

    assert "content-encoding" not in headers
    assert json.loads(body) == _LARGE


@pytest.mark.parametrize(
    "url",
    [
        "/small",
        "/text",
        "/stream?media_type=text/event-stream",
        "/stream?media_type=application/json",
        "/stream?media_type=application/json&sized=true",
        '/with-header?name=ETag&value="file-1"',
        "/with-header?name=Content-Disposition&value=attachment",
        "/with-header?name=Content-Range&value=bytes 0-9/10",
    ],
)
def test_other_responses_keep_their_bytes_and_headers(
    client: TestClient, url: str
) -> None:
    plain = _raw(client, url, {**_PROGRAM, "Accept-Encoding": "identity"})

    assert _raw(client, url, _PROGRAM) == plain
    assert "content-encoding" not in plain[1]


def test_does_not_compress_a_compressed_response_again(client: TestClient) -> None:
    _, headers = _raw(client, "/with-header?name=Content-Encoding&value=br", _PROGRAM)

    assert headers["content-encoding"] == "br"


def test_head_has_the_headers_of_get(client: TestClient) -> None:
    response = client.head("/large", headers=_PROGRAM)

    assert dict(response.headers) == _raw(client, "/large", _PROGRAM)[1]


def test_the_api_compresses_for_token_clients() -> None:
    assert TokenClientGZipMiddleware in [
        middleware.cls for middleware in get_application().user_middleware
    ]
