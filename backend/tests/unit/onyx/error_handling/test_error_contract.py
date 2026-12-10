"""Every error the API returns carries a machine-readable error_code.

OnyxError always did (see test_exceptions.py). These are the three paths that
did not: a bare HTTPException, a bare ValueError, and request validation. The
fields each handler returned before are kept, so existing readers of "detail"
and "message" are unaffected.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from opensearchpy.exceptions import ConnectionTimeout
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import DataError

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.main import log_http_error, validation_exception_handler, value_error_handler


class _Body(BaseModel):
    count: int


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str


class _MapBody(BaseModel):
    limits: dict[str, int]


_LEAKY_SQL = "INSERT INTO persona (display_priority) VALUES (%(p)s)"


_STREAM_FAILURE = "LLM provider closed the stream"
_FAKE_LOG_LINE = "ERROR fake log line"


class _ClientConflictError(Exception):
    status_code = 409


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    # Registered exactly as get_application does.
    for status_code in (400, 401, 403, 404, 500):
        app.add_exception_handler(status_code, log_http_error)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(ValueError, value_error_handler)

    @app.get("/http-error")
    def _http_error() -> None:
        raise HTTPException(status_code=404, detail="Connector not found")

    @app.get("/dict-detail")
    def _dict_detail() -> None:
        raise HTTPException(status_code=400, detail={"field": "name"})

    @app.get("/value-error")
    def _value_error() -> None:
        raise ValueError("Model 'gpt-9' is not valid for provider_id=3")

    @app.get("/unhandled")
    def _unhandled() -> None:
        raise DataError(_LEAKY_SQL, {"p": 2**31}, Exception("integer out of range"))

    @app.get("/client-status-error")
    def _client_status_error() -> None:
        raise _ClientConflictError("Name already taken")

    @app.get("/search-timeout")
    def _search_timeout() -> None:
        raise ConnectionTimeout("TIMEOUT", "Read timed out", Exception())

    @app.post("/validated")
    def _validated(body: _Body) -> None:  # noqa: ARG001
        return None

    @app.post("/strict")
    def _strict(body: _StrictBody) -> None:  # noqa: ARG001
        return None

    @app.post("/mapped")
    def _mapped(body: _MapBody) -> None:  # noqa: ARG001
        return None

    @app.get("/stream-fails")
    def _stream_fails() -> StreamingResponse:
        def chunks() -> Iterator[str]:
            yield "first chunk"
            raise ValueError(_STREAM_FAILURE)

        return StreamingResponse(chunks())

    @app.get("/items/{item_id}")
    def _item(item_id: int) -> None:  # noqa: ARG001
        return None

    @app.get("/stream-fails-with-newline")
    def _stream_fails_with_newline() -> StreamingResponse:
        def chunks() -> Iterator[str]:
            yield "first chunk"
            raise ValueError(f"bad input\n{_FAKE_LOG_LINE}")

        return StreamingResponse(chunks())

    return TestClient(app, raise_server_exceptions=False)


class TestCanonicalCodeForStatus:
    @pytest.mark.parametrize(
        "status_code,expected",
        [
            (400, "BAD_REQUEST"),
            (401, "UNAUTHENTICATED"),
            (403, "UNAUTHORIZED"),
            (404, "NOT_FOUND"),
            (409, "CONFLICT"),
            (422, "VALIDATION_ERROR"),
            (500, "INTERNAL_ERROR"),
            (503, "SERVICE_UNAVAILABLE"),
        ],
    )
    def test_known_statuses(self, status_code: int, expected: str) -> None:
        assert OnyxErrorCode.for_status(status_code).code == expected

    def test_unlisted_statuses_fall_back_by_class(self) -> None:
        assert OnyxErrorCode.for_status(418) is OnyxErrorCode.BAD_REQUEST
        assert OnyxErrorCode.for_status(507) is OnyxErrorCode.INTERNAL_ERROR

    def test_every_mapped_code_agrees_with_its_own_status(self) -> None:
        """A status must not map to a code that reports a different status.

        422 is the deliberate exception. VALIDATION_ERROR is declared 400,
        which is the right default for an OnyxError raise site, and it is still
        the right name for a rejected request body.
        """
        for status_code in (400, 401, 404, 409, 429, 500, 502, 503, 504):
            assert OnyxErrorCode.for_status(status_code).status_code == status_code

        assert OnyxErrorCode.for_status(422) is OnyxErrorCode.VALIDATION_ERROR


class TestHTTPExceptionContract:
    def test_body_carries_code_and_keeps_detail(self, client: TestClient) -> None:
        response = client.get("/http-error")

        assert response.status_code == 404
        assert response.json() == {
            "error_code": "NOT_FOUND",
            "detail": "Connector not found",
        }

    def test_a_non_string_detail_is_left_alone(self, client: TestClient) -> None:
        """detail may be a dict; the code is added beside it, not over it."""
        response = client.get("/dict-detail")

        assert response.status_code == 400
        body: dict[str, Any] = response.json()
        assert body["detail"] == {"field": "name"}
        assert body["error_code"] == "BAD_REQUEST"


class TestUnhandledExceptionContract:
    def test_body_is_generic(self, client: TestClient) -> None:
        response = client.get("/unhandled")

        assert response.status_code == 500
        assert response.json() == {
            "error_code": "INTERNAL_ERROR",
            "detail": "An internal server error occurred.",
        }
        assert "INSERT" not in response.text

    def test_a_client_status_keeps_its_message(self, client: TestClient) -> None:
        response = client.get("/client-status-error")

        assert response.status_code == 409
        assert response.json() == {
            "error_code": "CONFLICT",
            "detail": "Name already taken",
        }

    def test_a_non_integer_status_is_a_500(self, client: TestClient) -> None:
        """opensearch-py sets status_code to "TIMEOUT" on a connection timeout."""
        response = client.get("/search-timeout")

        assert response.status_code == 500
        assert response.json() == {
            "error_code": "INTERNAL_ERROR",
            "detail": "An internal server error occurred.",
        }


class TestErrorAfterResponseStarted:
    def test_original_exception_is_logged(
        self, client: TestClient, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Starlette wraps an error raised mid-stream in a RuntimeError. The
        log must still name the original error."""
        with caplog.at_level("ERROR"):
            client.get("/stream-fails")

        assert "response already started" in caplog.text
        assert f"ValueError: {_STREAM_FAILURE}" in caplog.text

    def test_exception_messages_cannot_add_log_lines(
        self, client: TestClient, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level("ERROR"):
            client.get("/stream-fails-with-newline")

        assert f"ValueError: bad input\\n{_FAKE_LOG_LINE}" in caplog.text
        assert f"\n{_FAKE_LOG_LINE}" not in caplog.text


class TestValueErrorContract:
    def test_body_gains_a_code_and_keeps_message(self, client: TestClient) -> None:
        response = client.get("/value-error")

        assert response.status_code == 400
        body: dict[str, Any] = response.json()
        # what this handler has always returned
        assert body["message"] == "Model 'gpt-9' is not valid for provider_id=3"
        # what a machine client can now match on
        assert body["error_code"] == "BAD_REQUEST"
        assert body["detail"] == body["message"]


class TestValidationErrorContract:
    def test_body_gains_a_code_and_keeps_its_fields(self, client: TestClient) -> None:
        response = client.post("/validated", json={"count": "not-a-number"})

        assert response.status_code == 422
        body: dict[str, Any] = response.json()
        assert body["status_code"] == 422
        assert body["data"] is None
        assert body["message"]
        assert body["error_code"] == "VALIDATION_ERROR"
        assert body["detail"] == body["message"]

    def test_log_names_the_failed_fields_but_not_their_values(
        self, client: TestClient, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level("WARNING"):
            client.post("/validated", json={"count": "sk-secret-value"})

        assert "POST /validated" in caplog.text
        assert "body.count" in caplog.text
        assert "int_parsing" in caplog.text
        assert "sk-secret-value" not in caplog.text

    @pytest.mark.parametrize(
        ("path", "payload", "error_type"),
        [
            ("/strict", {"name": "a", "sk_live_abc123": "x"}, "extra_forbidden"),
            ("/mapped", {"limits": {"sk_live_abc123": "x"}}, "int_parsing"),
        ],
    )
    def test_log_masks_keys_the_caller_chose(
        self,
        client: TestClient,
        caplog: pytest.LogCaptureFixture,
        path: str,
        payload: dict[str, Any],
        error_type: str,
    ) -> None:
        with caplog.at_level("WARNING"):
            response = client.post(path, json=payload)

        assert response.status_code == 422
        assert error_type in caplog.text
        assert "<key>" in caplog.text
        assert "sk_live_abc123" not in caplog.text

    def test_log_names_the_route_not_the_caller_path(
        self, client: TestClient, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level("WARNING"):
            response = client.get("/items/abc%0AERROR%20fake%20log%20line")

        assert response.status_code == 422
        assert "GET /items/{item_id}" in caplog.text
        assert _FAKE_LOG_LINE not in caplog.text
