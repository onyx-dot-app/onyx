import json
import math
import time
from typing import Any

import requests
import urllib3

from onyx.oauth.protocol import (
    OAuthFlowParams,
    authenticate_token_request,
    build_authorization_code_token_body,
)
from onyx.server.security.models import SSRFProtectionLevel, outbound_ssrf_params
from onyx.server.security.store import get_security_settings
from onyx.utils.logger import setup_logger
from onyx.utils.url import (
    BodyReadError,
    mount_ssrf_guard,
    read_bounded_body,
    validate_outbound_http_url,
)


def validate_oauth_endpoint_url(
    url: str,
    *,
    resolve_dns: bool = True,
    allow_http_when_unprotected: bool = False,
) -> None:
    """SSRF guard for admin-configured OAuth endpoints, shared by store-time
    (MCP upsert) and fetch-time (token exchange/refresh) so the policy can't
    drift. Validation is driven by the admin ``SSRF Protection`` setting: at the
    VALIDATE_* levels private/internal targets are blocked; when DISABLED,
    private + loopback become reachable while cloud-metadata stays blocked.
    ``https_only`` since OAuth endpoints must be TLS. ``resolve_dns=False`` skips
    the DNS lookup at store time; fetch time still resolves.

    ``allow_http_when_unprotected``: an integration's manual OAuth client may
    use http only when the admin set SSRF protection to DISABLED (a test or
    lab server). Every other level stays https-only."""
    level = get_security_settings().ssrf_protection_level
    params = outbound_ssrf_params(level)
    validate_outbound_http_url(
        url,
        allow_private_network=params.allow_private_network,
        https_only=not (
            allow_http_when_unprotected and level == SSRFProtectionLevel.DISABLED
        ),
        block_loopback_and_link_local=params.block_loopback_and_link_local,
        block_link_local_only=params.block_link_local_only,
        resolve_dns=resolve_dns,
    )


logger = setup_logger()

# A token answer is a few KB; the token URL can be the server of a member.
MAX_TOKEN_RESPONSE_BYTES = 1024 * 1024


def exchange_oauth_code_for_token(
    params: OAuthFlowParams,
    code: str,
    redirect_uri: str,
    *,
    code_verifier: str | None = None,
    allow_http_when_unprotected: bool = False,
) -> dict[str, Any]:
    """Exchange an authorization code for tokens at the token endpoint. Sends
    `code_verifier` when provided (PKCE). Returns the raw provider payload with
    a computed `expires_at`; raises `requests.HTTPError` on a non-2xx response."""
    data = build_authorization_code_token_body(
        code=code,
        redirect_uri=redirect_uri,
        client_id=params.client_id,
        code_verifier=code_verifier,
    )
    data, headers = authenticate_token_request(
        data,
        configured=params.token_endpoint_auth_method,
        client_id=params.client_id,
        client_secret=params.client_secret,
    )

    return _post_oauth_token_request(
        params.token_url,
        data,
        headers,
        allow_http_when_unprotected=allow_http_when_unprotected,
    )


class TokenEndpointError(requests.HTTPError):
    """The token endpoint answered with an error status. It keeps the bounded
    body, since the streamed response cannot be read again."""

    def __init__(self, status_code: int, content: bytes, content_type: str | None):
        super().__init__(f"OAuth token endpoint answered HTTP {status_code}")
        self.status_code = status_code
        self.content = content
        self.content_type = content_type


def _post_oauth_token_request(
    token_url: str,
    data: dict[str, str],
    headers: dict[str, str],
    *,
    allow_http_when_unprotected: bool = False,
) -> dict[str, Any]:
    """Validate the endpoint and token response before callers persist tokens.
    The request connects only to an address the SSRF setting allows."""
    validate_oauth_endpoint_url(
        token_url,
        resolve_dns=False,
        allow_http_when_unprotected=allow_http_when_unprotected,
    )
    policy = outbound_ssrf_params(get_security_settings().ssrf_protection_level)
    with mount_ssrf_guard(requests.Session(), policy) as session:
        response = session.post(
            token_url,
            data=data,
            headers={**headers, "Accept": "application/json"},
            timeout=30,
            allow_redirects=False,
            stream=True,
        )
        # The token URL can be the server of a member: read a bounded body.
        try:
            body = read_bounded_body(
                response,
                max_bytes=MAX_TOKEN_RESPONSE_BYTES,
                deadline_seconds=30,
            )
        except (BodyReadError, urllib3.exceptions.HTTPError) as error:
            # A dropped connection or broken encoding is a failed request too.
            raise requests.RequestException(
                f"the token response could not be read ({type(error).__name__})"
            ) from error
        finally:
            response.close()
    if response.status_code >= 400:
        raise TokenEndpointError(
            response.status_code,
            body.content,
            response.headers.get("content-type"),
        )
    if 300 <= response.status_code < 400:
        raise ValueError("OAuth token endpoint must not redirect")

    token_data = json.loads(body.content)
    if (
        not isinstance(token_data, dict)
        or not isinstance(token_data.get("access_token"), str)
        or not token_data["access_token"]
    ):
        raise ValueError("OAuth token response must contain a non-empty access token")
    if "expires_in" in token_data:
        expires_in = token_data["expires_in"]
        try:
            valid_expiration = (
                not isinstance(expires_in, bool)
                and isinstance(expires_in, (int, float))
                and math.isfinite(expires_in)
                and expires_in >= 0
            )
        except OverflowError:
            valid_expiration = False
        if not valid_expiration:
            raise ValueError("OAuth token response has an invalid expiration")
        token_data["expires_at"] = int(time.time()) + expires_in
    return token_data
