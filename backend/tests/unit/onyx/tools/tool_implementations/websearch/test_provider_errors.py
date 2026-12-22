from __future__ import annotations

import logging
import time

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
SIGN_IN_PAGE = (
    b"<html><body>Sign in at https://sso.corp.internal/login?next="
    b"http://searxng.internal:8080/search</body></html>"
)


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
    ],
)
def test_status_error_carries_the_json_reason(body: bytes, detail: str) -> None:
    error = _fail(400, body)

    assert str(error) == f"Provider returned HTTP 400: {detail}"
    assert error.status_code == 400


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        (
            "Upstream http://playwright-service:3000/scrape?key=SECRET failed",
            "Upstream <address> failed",
        ),
        ("connect ECONNREFUSED 10.0.4.17:3002", "connect ECONNREFUSED <address>"),
        ("no route to searxng.internal:8080 now", "no route to <address> now"),
        ("searxng.internal:8 refused", "<address> refused"),
        ("upstream [fd00::1]:8080 down", "upstream <address> down"),
        ("upstream fd12:3456:789a::1 down", "upstream <address> down"),
        ("Not enough credits", "Not enough credits"),
    ],
)
def test_json_reason_keeps_addresses_out(reason: str, expected: str) -> None:
    body = f'{{"error": "{reason}"}}'.encode()

    assert str(_fail(500, body)) == f"Provider returned HTTP 500: {expected}"


def test_every_provider_error_keeps_addresses_out() -> None:
    error = WebProviderError(
        "Firecrawl", "search failed: cannot reach http://10.0.4.17:3002/v2/search"
    )

    assert str(error) == "Firecrawl search failed: cannot reach <address>"


def test_json_reason_is_bounded() -> None:
    message = str(_fail(500, b'{"message": "' + b"x" * 5000 + b'"}'))

    assert len(message) < 400
    assert message.endswith("...")


def test_long_reason_is_sanitized_quickly() -> None:
    reason = "a." * 50_000 + "a"
    started = time.monotonic()

    message = str(WebProviderError("Provider", reason))

    assert time.monotonic() - started < 0.5
    assert message.endswith("...")


def test_address_cut_by_the_scan_limit_stays_out() -> None:
    reason = "fetch https://example.com/" + "x" * 1134 + " via searxng.internal:8080"

    message = str(_fail(500, f'{{"error": "{reason}"}}'.encode()))

    assert "searxng" not in message


def test_json_string_body_is_not_a_reason() -> None:
    assert str(_fail(400, b'"proxy diagnostic"')) == "Provider returned HTTP 400"


@pytest.mark.parametrize("body", [SIGN_IN_PAGE, b""])
def test_status_error_without_a_json_reason_logs_the_body_only(
    body: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        error = _fail(502, body)

    assert str(error) == "Provider returned HTTP 502"
    if body:
        assert "sso.corp.internal" in caplog.text


def test_non_json_success_body_is_logged_and_not_retried(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        error = _fail(200, SIGN_IN_PAGE)

    assert str(error) == "Provider returned a response that is not JSON"
    assert is_retryable_provider_error(error) is False
    assert "sso.corp.internal" in caplog.text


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


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (401, "The API key is not valid. Provider returned HTTP 401"),
        (403, "The API key is not valid. Provider returned HTTP 403"),
        (402, "The account has insufficient credits. Provider returned HTTP 402"),
        (429, "The API rate limit was exceeded. Provider returned HTTP 429"),
        (500, "The connection test failed. Provider returned HTTP 500"),
    ],
)
def test_connection_test_error_follows_the_status(
    status_code: int, expected: str
) -> None:
    error = connection_test_error(OnyxErrorCode.BAD_REQUEST, _fail(status_code))

    assert error.detail == expected
