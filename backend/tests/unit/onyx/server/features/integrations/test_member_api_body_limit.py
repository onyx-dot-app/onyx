"""The member integration routes refuse a body over the limit before FastAPI
reads all of it and parses it."""

from collections.abc import Iterator
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from onyx.error_handling.exceptions import register_onyx_exception_handlers
from onyx.server.features.integrations import api

_LIMIT = 20 * 1024 * 1024


def _client() -> TestClient:
    app = FastAPI()
    register_onyx_exception_handlers(app)
    app.include_router(api.router)
    app.dependency_overrides[api._spec_reader] = lambda: None
    return TestClient(app)


def _chunks(size: int) -> Iterator[bytes]:
    yield b'{"openapi_document": "'
    for _ in range(size // (1024 * 1024)):
        yield b"x" * (1024 * 1024)
    yield b'"}'


def test_a_spec_body_over_the_limit_is_refused_before_the_parse() -> None:
    with patch.object(api.admin_api, "import_openapi_spec") as import_spec:
        response = _client().post(
            "/integrations/openapi",
            content=_chunks(_LIMIT + 1024 * 1024),
            headers={"Content-Type": "application/json"},
        )
    assert response.status_code == 413
    import_spec.assert_not_called()


def test_a_declared_length_over_the_limit_is_refused_before_the_read() -> None:
    with patch.object(api.admin_api, "import_openapi_spec") as import_spec:
        response = _client().post(
            "/integrations/openapi",
            content=b"{}",
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(_LIMIT + 1),
            },
        )
    assert response.status_code == 413
    import_spec.assert_not_called()


def test_a_body_under_the_limit_reaches_the_route() -> None:
    with patch.object(
        api.admin_api,
        "import_openapi_spec",
        return_value={"openapi_document": "{}", "base_url": "", "endpoints": []},
    ) as import_spec:
        response = _client().post(
            "/integrations/openapi", json={"spec_url": "https://x.example.com"}
        )
    assert response.status_code == 200
    assert import_spec.call_args.args[0].spec_url == "https://x.example.com"
