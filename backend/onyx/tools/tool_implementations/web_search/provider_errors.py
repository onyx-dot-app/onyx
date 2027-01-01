import re
from collections.abc import Callable
from typing import Any

import requests

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.logger import setup_logger
from onyx.utils.url import HostnameResolutionError, SSRFException

logger = setup_logger()

_MAX_DETAIL_CHARS = 300
_TRANSIENT_STATUSES = frozenset({408, 429})
# Providers name the reason under one of these keys, sometimes one level down
# (for example `{"error": {"message": ...}}`).
_DETAIL_KEYS = ("error", "message", "detail")
# Self-hosted providers can name their internal services in an error reason.
_ADDRESS_PATTERN = re.compile(
    r"\b[a-z][a-z0-9+.-]*://\S+"
    r"|\[[0-9a-f:.]*:[0-9a-f:.]*\](?::\d+)?"
    r"|(?<![\w:])(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}(?![\w:])"
    r"|\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"
    r"|\b[\w-]+(?:\.[\w-]+)*:\d{1,5}\b",
    re.IGNORECASE,
)
# The host:port pattern backtracks on long dotted text, so it scans only a
# prefix that still covers the bounded message. The token cut at the limit is
# dropped, because a cut address no longer matches the pattern.
_MAX_SCANNED_CHARS = _MAX_DETAIL_CHARS * 4
_TRAILING_TOKEN = re.compile(r"\S*$")


class WebProviderError(Exception):
    """A web search or web content provider call failed.

    The message names the provider and the reason, for example
    `Serper returned HTTP 400: Not enough credits` or
    `Google PSE request failed: timed out`. It never contains a URL, query or
    host, because some providers take the API key as a query parameter and
    self-hosted ones run on internal hosts. For the same reason it never
    contains a raw response body, which a proxy or sign-in page in front of a
    self-hosted provider can fill with internal addresses; only a reason from
    the provider's JSON error fields appears. Each reason passes through
    `safe_provider_reason`.
    """

    def __init__(
        self,
        provider: str,
        reason: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(f"{provider} {safe_provider_reason(reason)}")
        self.status_code = status_code
        self.retryable = retryable


def _json_error_text(payload: object) -> str | None:
    if not isinstance(payload, dict):
        return None
    for key in _DETAIL_KEYS:
        value = payload.get(key)
        found = value.strip() if isinstance(value, str) else _json_error_text(value)
        if found:
            return found
    return None


def _bounded(text: str) -> str:
    text = " ".join(text.split())
    if len(text) > _MAX_DETAIL_CHARS:
        return text[:_MAX_DETAIL_CHARS] + "..."
    return text


def safe_provider_reason(reason: str) -> str:
    """Bound provider-supplied text and replace each URL or address in it with
    `<address>`, so it can reach the model and API callers."""
    if len(reason) > _MAX_SCANNED_CHARS:
        reason = _TRAILING_TOKEN.sub("", reason[:_MAX_SCANNED_CHARS]) + "..."
    return _bounded(_ADDRESS_PATTERN.sub("<address>", reason))


def request_provider_json(provider: str, send: Callable[[], requests.Response]) -> Any:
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
        reason = _json_error_text(payload)
        if reason is None:
            logger.warning(
                "%s returned HTTP %s with body: %s",
                provider,
                status,
                _bounded(response.text or ""),
            )
        raise WebProviderError(
            provider,
            f"returned HTTP {status}: {reason}"
            if reason
            else f"returned HTTP {status}",
            status_code=status,
            retryable=status in _TRANSIENT_STATUSES or status >= 500,
        )
    if payload is None:
        logger.warning(
            "%s returned a body that is not JSON: %s",
            provider,
            _bounded(response.text or ""),
        )
        raise WebProviderError(provider, "returned a response that is not JSON")
    return payload


def is_retryable_provider_error(error: BaseException) -> bool:
    return isinstance(error, WebProviderError) and error.retryable


def connection_test_error(
    error_code: OnyxErrorCode, error: WebProviderError
) -> OnyxError:
    if error.status_code in (401, 403):
        return OnyxError(error_code, f"The API key is not valid. {error}")
    if error.status_code == 402:
        return OnyxError(error_code, f"The account has insufficient credits. {error}")
    if error.status_code == 429:
        return OnyxError(error_code, f"The API rate limit was exceeded. {error}")
    return OnyxError(error_code, f"The connection test failed. {error}")
