import json
from unittest.mock import Mock

import pytest
import requests

from onyx.connectors.coda import connector as coda


def response(status: int, body: bytes, reason: str = "OK") -> requests.Response:
    result = requests.Response()
    result.status_code = status
    result.reason = reason
    result._content = body
    return result


@pytest.mark.parametrize("load", ["full", "poll"])
def test_malformed_success_does_not_complete_empty_sync(
    monkeypatch: pytest.MonkeyPatch, load: str
) -> None:
    # A proxy can return HTML with HTTP 200, including on later requests
    # after initial connector validation succeeds.
    responses = Mock(
        side_effect=[response(200, b'{"items":[]}')]
        + [response(200, b"<html>upstream error</html>")] * 3
    )
    monkeypatch.setattr(coda.rl_requests, "get", responses)
    monkeypatch.setattr("tenacity.nap.time.sleep", lambda _: None)
    connector = coda.CodaConnector()
    connector.load_credentials({"coda_bearer_token": "test-token"})
    with pytest.raises(
        coda.CodaClientRequestFailedError, match="Invalid JSON response"
    ):
        list(
            connector.load_from_state()
            if load == "full"
            else connector.poll_source(0, 1)
        )
    assert responses.call_count == 4  # the validation request plus 3 retries


@pytest.mark.parametrize("body", [b"[]", b"null", b'"unexpected"', b"42"])
def test_success_response_must_be_json_object(
    monkeypatch: pytest.MonkeyPatch, body: bytes
) -> None:
    monkeypatch.setattr(coda.rl_requests, "get", Mock(return_value=response(200, body)))
    with pytest.raises(
        coda.CodaClientRequestFailedError, match="Expected a JSON object"
    ):
        coda.CodaApiClient("test-token").get("docs")


def test_valid_empty_listing_is_still_successful(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        coda.rl_requests, "get", Mock(return_value=response(200, b'{"items":[]}'))
    )
    connector = coda.CodaConnector()
    connector.load_credentials({"coda_bearer_token": "test-token"})
    assert list(connector.load_from_state()) == []
    assert list(connector.poll_source(0, 1)) == []


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b"<html>not found</html>", "Not Found"),
        (b"[]", "Not Found"),
        (b'{"error":"unstructured"}', "Not Found"),
        (
            json.dumps({"error": {"message": "Document missing"}}).encode(),
            "Document missing",
        ),
    ],
)
def test_error_response_keeps_http_status_and_message(
    monkeypatch: pytest.MonkeyPatch, body: bytes, expected: str
) -> None:
    monkeypatch.setattr(
        coda.rl_requests, "get", Mock(return_value=response(404, body, "Not Found"))
    )
    with pytest.raises(coda.CodaClientRequestFailedError, match=expected) as error:
        coda.CodaApiClient("test-token").get("docs")
    assert error.value.status_code == 404


def test_valid_page_content_is_still_indexed(monkeypatch: pytest.MonkeyPatch) -> None:
    timestamp = "2026-01-01T00:00:00+00:00"
    doc = {
        "id": "doc-1",
        "browserLink": "https://coda.io/d/doc-1",
        "name": "example",
        "createdAt": timestamp,
        "updatedAt": timestamp,
        "workspace": {"id": "workspace-1", "name": "Workspace"},
    }
    page = {
        "id": "page-1",
        "browserLink": "https://coda.io/d/doc-1/page-1",
        "name": "Example page",
        "contentType": "canvas",
        "createdAt": timestamp,
        "updatedAt": timestamp,
    }
    payloads = [
        {"items": []},  # credentials check
        {"items": [doc]},
        {"items": [page]},
        {"items": [{"itemContent": {"content": "Real content"}}]},
        {"items": []},  # tables
    ]
    monkeypatch.setattr(
        coda.rl_requests,
        "get",
        Mock(
            side_effect=[response(200, json.dumps(body).encode()) for body in payloads]
        ),
    )
    connector = coda.CodaConnector()
    connector.load_credentials({"coda_bearer_token": "test-token"})
    (document,) = [doc for batch in connector.load_from_state() for doc in batch]
    assert isinstance(document, coda.Document)
    assert document.id == "coda-page-doc-1-page-1"
    assert isinstance(document.sections[0], coda.TextSection)
    assert "Real content" in document.sections[0].text


@pytest.mark.parametrize("load", ["full", "poll"])
@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (200, b"<html>upstream error</html>", "Invalid JSON response"),
        (200, b"null", "Expected a JSON object"),
        (200, b'{"items":[]}', None),
        (404, b"not found", None),
        (500, b"server error", None),
    ],
)
def test_page_content_response_preserves_index_integrity(
    monkeypatch: pytest.MonkeyPatch,
    load: str,
    status: int,
    body: bytes,
    error: str | None,
) -> None:
    timestamp = "2026-01-01T00:00:00+00:00"
    doc = {
        "id": "doc-1",
        "browserLink": "https://coda.io/d/doc-1",
        "name": "example",
        "createdAt": timestamp,
        "updatedAt": timestamp,
        "workspace": {"id": "workspace-1", "name": "Workspace"},
    }
    page = {
        "id": "page-1",
        "browserLink": "https://coda.io/d/doc-1/page-1",
        "name": "Example page",
        "contentType": "canvas",
        "createdAt": timestamp,
        "updatedAt": timestamp,
    }
    calls = Mock(
        side_effect=[
            response(200, b'{"items":[]}'),
            response(200, json.dumps({"items": [doc]}).encode()),
            response(200, json.dumps({"items": [page]}).encode()),
        ]
        + [response(status, body)] * (3 if error or status == 500 else 1)
        + [response(200, b'{"items":[]}')]
    )
    monkeypatch.setattr(coda.rl_requests, "get", calls)
    monkeypatch.setattr("tenacity.nap.time.sleep", lambda _: None)
    connector = coda.CodaConnector()
    connector.load_credentials({"coda_bearer_token": "test-token"})
    batches = (
        connector.load_from_state()
        if load == "full"
        else connector.poll_source(0, 1800000000)
    )
    if error:
        with pytest.raises(coda.CodaClientRequestFailedError, match=error):
            list(batches)
        assert calls.call_count == 6
    else:
        (document,) = [doc for batch in batches for doc in batch]
        assert isinstance(document, coda.Document)
        assert document.id == "coda-page-doc-1-page-1"
