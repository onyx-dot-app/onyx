from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import urljoin, urlparse

from onyx.connectors.cross_connector_utils.rate_limit_wrapper import (
    wrap_request_to_handle_ratelimiting,
)
from onyx.connectors.outbound_http import connector_http_session
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError

logger = logging.getLogger(__name__)

# Requests timeout in seconds.
_CANVAS_CALL_TIMEOUT: int = 30
_CANVAS_API_VERSION: str = "/api/v1"
# Matches the "next" URL in a Canvas Link header, e.g.:
#   <https://canvas.example.com/api/v1/courses?page=2>; rel="next"
# Captures the URL inside the angle brackets.
_NEXT_LINK_PATTERN: re.Pattern[str] = re.compile(r'<([^>]+)>;\s*rel="next"')


_STATUS_TO_ERROR_CODE: dict[int, OnyxErrorCode] = {
    401: OnyxErrorCode.CREDENTIAL_EXPIRED,
    403: OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
    404: OnyxErrorCode.BAD_GATEWAY,
}


def _error_code_for_status(status_code: int) -> OnyxErrorCode:
    """Map an HTTP status code to the appropriate OnyxErrorCode.

    Expects a >= 400 status code. Known codes (401, 403, 404) are
    mapped to specific error codes; all other codes (unrecognised 4xx
    and 5xx) map to BAD_GATEWAY as unexpected upstream errors.

    Note: 429 is intentionally omitted — the rate limit wrapper
    handles rate limits transparently at the HTTP layer, so 429
    responses never reach this function.
    """
    if status_code in _STATUS_TO_ERROR_CODE:
        return _STATUS_TO_ERROR_CODE[status_code]
    return OnyxErrorCode.BAD_GATEWAY


class CanvasUnsafeUrlError(OnyxError):
    """A URL Canvas returned points off the configured host or scheme.

    Callers must stop the run: following it could leak the bearer token."""

    def __init__(self, detail: str) -> None:
        super().__init__(OnyxErrorCode.BAD_GATEWAY, detail)


class CanvasApiClient:
    def __init__(
        self,
        bearer_token: str,
        canvas_base_url: str,
    ) -> None:
        parsed_base = urlparse(canvas_base_url)
        if not parsed_base.hostname:
            raise ValueError("canvas_base_url must include a valid host")
        if parsed_base.scheme != "https":
            raise ValueError("canvas_base_url must use https")

        self._bearer_token = bearer_token
        self.base_url = (
            canvas_base_url.rstrip("/").removesuffix(_CANVAS_API_VERSION)
            + _CANVAS_API_VERSION
        )
        # Hostname is already validated above; reuse parsed_base instead
        # of re-parsing.  Used by _validate_same_host to check pagination URLs.
        self._expected_host: str = parsed_base.hostname
        self._expected_port: int = (
            parsed_base.port if parsed_base.port is not None else 443
        )
        self._session = connector_http_session()

    def get(
        self,
        endpoint: str = "",
        params: dict[str, Any] | None = None,
        full_url: str | None = None,
    ) -> tuple[Any, str | None]:
        """Make a GET request to the Canvas API.

        Returns a tuple of (json_body, next_url).
        next_url is parsed from the Link header and is None if there are no more pages.
        If full_url is provided, it is used directly (for following pagination links).

        """
        # full_url is used when following pagination (Canvas returns the
        # next-page URL in the Link header).  For the first request we build
        # the URL from the endpoint name instead.
        if full_url:
            self._validate_same_host(full_url)
        url = full_url or self._build_url(endpoint)
        headers = self._build_headers()

        request_params = params if not full_url else None
        for redirect_count in range(6):
            response = wrap_request_to_handle_ratelimiting(self._session.get)(
                url,
                headers=headers,
                params=request_params,
                timeout=_CANVAS_CALL_TIMEOUT,
                allow_redirects=False,
            )
            if response.status_code not in (301, 302, 303, 307, 308):
                break
            location = response.headers.get("Location")
            response.close()
            if not location or redirect_count == 5:
                raise OnyxError(OnyxErrorCode.BAD_GATEWAY, "Invalid Canvas redirect")
            url = urljoin(response.url, location)
            self._validate_same_host(url)
            request_params = None

        if response.status_code >= 400:
            logger.warning(
                "Canvas answered %d: %s", response.status_code, response.text[:500]
            )
            raise OnyxError(
                _error_code_for_status(response.status_code),
                detail=f"Canvas answered HTTP {response.status_code}",
                status_code_override=response.status_code,
            )

        try:
            response_json = response.json()
        except ValueError as e:
            raise OnyxError(
                OnyxErrorCode.BAD_GATEWAY,
                detail=f"Invalid JSON in Canvas response: {e}",
            )

        next_url = self._parse_next_link(response.headers.get("Link", ""))
        return response_json, next_url

    def _validate_same_host(self, url: str) -> None:
        expected_host = self._expected_host
        try:
            parsed_url = urlparse(url)
            port = parsed_url.port if parsed_url.port is not None else 443
        except ValueError as exc:
            raise CanvasUnsafeUrlError("Invalid Canvas pagination URL") from exc
        if (
            parsed_url.hostname != expected_host
            or port != self._expected_port
            or parsed_url.username is not None
            or parsed_url.password is not None
        ):
            raise CanvasUnsafeUrlError(
                "Canvas pagination returned an unexpected host "
                f"({parsed_url.hostname}); expected {expected_host}"
            )
        if parsed_url.scheme != "https":
            raise CanvasUnsafeUrlError(
                f"Canvas pagination link must use https, got {parsed_url.scheme!r}"
            )

    def _parse_next_link(self, link_header: str) -> str | None:
        """Extract the 'next' URL from a Canvas Link header.

        Only returns URLs whose host matches the configured Canvas base URL
        to prevent leaking the bearer token to arbitrary hosts.
        """
        for match in _NEXT_LINK_PATTERN.finditer(link_header):
            url = match.group(1)
            self._validate_same_host(url)
            return url
        return None

    def _build_headers(self) -> dict[str, str]:
        """Return the Authorization header with the bearer token."""
        return {"Authorization": f"Bearer {self._bearer_token}"}

    def _build_url(self, endpoint: str) -> str:
        """Build a full Canvas API URL from an endpoint path.

        Assumes endpoint is non-empty (e.g. ``"courses"``, ``"announcements"``).
        Only called on a first request, endpoint must be set for first request.
        Verify endpoint exists in case of future changes where endpoint might be optional.
        Leading slashes are stripped to avoid double-slash in the result.
        self.base_url is already normalized with no trailing slash.
        """
        final_url = self.base_url
        clean_endpoint = endpoint.lstrip("/")
        if clean_endpoint:
            final_url += "/" + clean_endpoint
        return final_url

    def paginate(
        self,
        endpoint: str,
        params: dict[str, Any] | None = None,
    ) -> Iterator[list[Any]]:
        """Yield each page of results, following Link-header pagination.

        Makes the first request with endpoint + params, then follows
        next_url from Link headers for subsequent pages.
        """
        response, next_url = self.get(endpoint, params=params)
        while True:
            if not response:
                break
            yield response
            if not next_url:
                break
            response, next_url = self.get(full_url=next_url)
