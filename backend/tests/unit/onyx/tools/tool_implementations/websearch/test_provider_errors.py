from __future__ import annotations

import pytest
import requests

from onyx.tools.tool_implementations.web_search.provider_errors import (
    WebProviderHTTPError,
    is_retryable_provider_error,
    raise_for_provider_status,
)


def _response(status_code: int, body: bytes, url: str = "") -> requests.Response:
    response = requests.Response()
    response.status_code = status_code
    response._content = body
    response.url = url
    return response


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        (b'{"message":"Not enough credits","statusCode":400}', "Not enough credits"),
        (
            b'{"success":false,"code":"ENDPOINT_REMOVED","error":"/v1/scrape is gone"}',
            "/v1/scrape is gone",
        ),
        (
            b'{"error":{"code":403,"message":"API key not valid."}}',
            "API key not valid.",
        ),
        (
            b'{"detail":{"error":"Unauthorized: missing key"}}',
            "Unauthorized: missing key",
        ),
        (b"<html>\n  Bad   Gateway\n</html>", "<html> Bad Gateway </html>"),
        (b"", "no details"),
    ],
)
def test_error_message_carries_provider_detail(body: bytes, detail: str) -> None:
    with pytest.raises(WebProviderHTTPError) as exc_info:
        raise_for_provider_status("Provider", _response(400, body))

    assert str(exc_info.value) == f"Provider returned HTTP 400: {detail}"
    assert exc_info.value.status_code == 400


def test_error_message_bounds_the_body_and_omits_the_url() -> None:
    response = _response(
        500, b"x" * 5000, url="https://customsearch.googleapis.com/?key=SECRET"
    )

    with pytest.raises(WebProviderHTTPError) as exc_info:
        raise_for_provider_status("Google PSE", response)

    message = str(exc_info.value)
    assert len(message) < 400
    assert message.endswith("...")
    assert "SECRET" not in message


def test_success_status_does_not_raise() -> None:
    raise_for_provider_status("Provider", _response(200, b"not json"))


@pytest.mark.parametrize(
    ("status_code", "retryable"),
    [
        (400, False),
        (401, False),
        (402, False),
        (404, False),
        (408, True),
        (429, True),
        (500, True),
        (503, True),
    ],
)
def test_only_transient_statuses_are_retried(status_code: int, retryable: bool) -> None:
    error = WebProviderHTTPError("Provider", _response(status_code, b""))

    assert is_retryable_provider_error(error) is retryable


def test_errors_without_a_status_are_retried() -> None:
    assert is_retryable_provider_error(requests.ConnectionError("reset")) is True
