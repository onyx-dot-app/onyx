from __future__ import annotations

import pytest
import requests

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.tools.tool_implementations.web_search.provider_errors import (
    WebProviderError,
    connection_test_error,
    is_retryable_provider_error,
    request_provider_json,
)
from onyx.utils.url import HostnameResolutionError, SSRFException

SECRET_URL = "https://customsearch.googleapis.com/customsearch/v1?key=SECRET&q=onyx"


def _response(status_code: int, body: bytes) -> requests.Response:
    response = requests.Response()
    response.status_code = status_code
    response._content = body
    response.url = SECRET_URL
    return response


def _fail(status_code: int, body: bytes = b"") -> WebProviderError:
    with pytest.raises(WebProviderError) as exc_info:
        request_provider_json("Provider", lambda: _response(status_code, body))
    return exc_info.value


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
def test_status_error_carries_provider_detail(body: bytes, detail: str) -> None:
    error = _fail(400, body)

    assert str(error) == f"Provider returned HTTP 400: {detail}"
    assert error.status_code == 400


def test_status_error_bounds_the_body_and_omits_the_url() -> None:
    message = str(_fail(500, b"x" * 5000))

    assert len(message) < 400
    assert message.endswith("...")
    assert "SECRET" not in message


@pytest.mark.parametrize(
    ("raised", "reason", "retryable"),
    [
        (requests.ConnectTimeout(SECRET_URL), "timed out", True),
        (requests.ReadTimeout(SECRET_URL), "timed out", True),
        (requests.ConnectionError(SECRET_URL), "connection error", True),
        (
            HostnameResolutionError(SECRET_URL),
            "the host name did not resolve",
            True,
        ),
        (SSRFException(SECRET_URL), "the destination is not allowed", False),
        (requests.TooManyRedirects(SECRET_URL), "TooManyRedirects", False),
    ],
)
def test_transport_error_names_only_the_failure_kind(
    raised: Exception, reason: str, retryable: bool
) -> None:
    def _send() -> requests.Response:
        raise raised

    with pytest.raises(WebProviderError) as exc_info:
        request_provider_json("Google PSE", _send)

    assert str(exc_info.value) == f"Google PSE request failed: {reason}"
    assert is_retryable_provider_error(exc_info.value) is retryable


def test_non_json_success_body_is_a_retryable_provider_error() -> None:
    error = _fail(200, b"<html>maintenance</html>")

    assert str(error) == (
        "Provider returned a response that is not JSON: <html>maintenance</html>"
    )
    assert is_retryable_provider_error(error) is True


def test_redirect_is_a_provider_error() -> None:
    error = _fail(307)

    assert "returned a redirect (HTTP 307)" in str(error)
    assert is_retryable_provider_error(error) is False


def test_success_returns_the_json_body() -> None:
    assert request_provider_json("Provider", lambda: _response(200, b'{"a": 1}')) == {
        "a": 1
    }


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
    assert is_retryable_provider_error(_fail(status_code)) is retryable


def test_errors_from_our_own_code_are_not_retried() -> None:
    assert is_retryable_provider_error(ValueError("bug")) is False


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (401, "Invalid Provider API key: Provider returned HTTP 401"),
        (403, "Invalid Provider API key: Provider returned HTTP 403"),
        (402, "Provider account has insufficient credits: Provider returned HTTP 402"),
        (429, "Provider API rate limit exceeded: Provider returned HTTP 429"),
        (500, "Provider API key validation failed: Provider returned HTTP 500"),
    ],
)
def test_connection_test_error_follows_the_status(
    status_code: int, expected: str
) -> None:
    error = connection_test_error(OnyxErrorCode.BAD_REQUEST, _fail(status_code))

    assert error.detail.startswith(expected)
