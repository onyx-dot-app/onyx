from collections.abc import Callable
from typing import Any

import requests

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.url import HostnameResolutionError, SSRFException

_MAX_DETAIL_CHARS = 300
_TRANSIENT_STATUSES = frozenset({408, 429})
# Providers name the reason under one of these keys, sometimes one level down
# (for example `{"error": {"message": ...}}`).
_DETAIL_KEYS = ("error", "message", "detail")


class WebProviderError(Exception):
    """A web search or web content provider call failed.

    The message names the provider and the reason, for example
    `Serper returned HTTP 400: Not enough credits` or
    `Google PSE request failed: timed out`. It never contains a URL, query or
    host, because some providers take the API key as a query parameter and
    self-hosted ones run on internal hosts.
    """

    def __init__(
        self,
        provider: str,
        reason: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(f"{provider} {reason}")
        self.provider = provider
        self.status_code = status_code
        self.retryable = retryable


def _json_error_text(payload: object) -> str | None:
    if isinstance(payload, str):
        return payload.strip() or None
    if isinstance(payload, dict):
        for key in _DETAIL_KEYS:
            found = _json_error_text(payload.get(key))
            if found:
                return found
    return None


def _body_excerpt(response: requests.Response, payload: object) -> str:
    detail = " ".join((_json_error_text(payload) or response.text or "").split())
    if len(detail) > _MAX_DETAIL_CHARS:
        return detail[:_MAX_DETAIL_CHARS] + "..."
    return detail or "no details"


def request_provider_json(provider: str, send: Callable[[], requests.Response]) -> Any:
    """Send one provider request and return its JSON body. Every failure
    raises `WebProviderError`."""
    try:
        response = send()
    except requests.Timeout as exc:
        raise WebProviderError(
            provider, "request failed: timed out", retryable=True
        ) from exc
    except requests.ConnectionError as exc:
        raise WebProviderError(
            provider, "request failed: connection error", retryable=True
        ) from exc
    except HostnameResolutionError as exc:
        raise WebProviderError(
            provider,
            "request failed: the host name did not resolve",
            retryable=True,
        ) from exc
    except SSRFException as exc:
        raise WebProviderError(
            provider, "request failed: the destination is not allowed"
        ) from exc
    except requests.RequestException as exc:
        raise WebProviderError(
            provider, f"request failed: {type(exc).__name__}"
        ) from exc

    status = response.status_code
    if 300 <= status < 400:
        raise WebProviderError(
            provider,
            f"returned a redirect (HTTP {status}); configure the final endpoint URL",
            status_code=status,
        )
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if status >= 400:
        raise WebProviderError(
            provider,
            f"returned HTTP {status}: {_body_excerpt(response, payload)}",
            status_code=status,
            retryable=status in _TRANSIENT_STATUSES or status >= 500,
        )
    if payload is None:
        raise WebProviderError(
            provider,
            f"returned a response that is not JSON: {_body_excerpt(response, None)}",
            retryable=True,
        )
    return payload


def is_retryable_provider_error(error: BaseException) -> bool:
    """`retry_if` for provider calls: a rejected request fails the same way
    again, so only transient failures are retried."""
    return isinstance(error, WebProviderError) and error.retryable


def connection_test_error(
    error_code: OnyxErrorCode, error: WebProviderError
) -> OnyxError:
    """The admin-facing error for a failed provider connection test."""
    provider = error.provider
    if error.status_code in (401, 403):
        return OnyxError(error_code, f"Invalid {provider} API key: {error}")
    if error.status_code == 402:
        return OnyxError(
            error_code, f"{provider} account has insufficient credits: {error}"
        )
    if error.status_code == 429:
        return OnyxError(error_code, f"{provider} API rate limit exceeded: {error}")
    return OnyxError(error_code, f"{provider} API key validation failed: {error}")
