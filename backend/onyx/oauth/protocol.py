"""Pure request construction for outgoing OAuth authorization-code flows."""

import base64
from collections.abc import Collection, Mapping
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse

from pydantic import BaseModel

from onyx.db.enums import OAuthTokenEndpointAuthMethod

OAUTH_RESPONSE_TYPE_CODE = "code"
OAUTH_GRANT_TYPE_AUTHORIZATION_CODE = "authorization_code"
OAUTH_PKCE_CHALLENGE_METHOD_S256 = "S256"

# Providers that issue a refresh token only when the authorization request
# explicitly asks for offline access, keyed by authorization-endpoint host.
# Without these params the grant dies at access-token expiry with no way to
# refresh. Explicitly configured params always win over these defaults.
_OFFLINE_ACCESS_AUTH_PARAMS_BY_HOST: dict[str, dict[str, str]] = {
    # `prompt=consent` because Google issues a refresh token only on flows
    # that show the consent screen; a silent re-auth would leave a reconnected
    # config without one. Matches Onyx's own Google login flow.
    "accounts.google.com": {"access_type": "offline", "prompt": "consent"},
}

_PROTOCOL_AUTHORIZATION_PARAMS = frozenset(
    {
        "client_id",
        "code_challenge",
        "code_challenge_method",
        "redirect_uri",
        "response_type",
        "scope",
        "state",
    }
)


def ensure_offline_access_auth_params(authorization_url: str) -> str:
    """Merge missing offline-access params into a built authorize URL.
    Params already in the URL win."""
    parsed = urlparse(authorization_url)
    defaults = _OFFLINE_ACCESS_AUTH_PARAMS_BY_HOST.get((parsed.hostname or "").lower())
    if not defaults:
        return authorization_url
    query = parse_qsl(parsed.query, keep_blank_values=True)
    configured_keys = {key for key, _ in query}
    missing = {
        key: value for key, value in defaults.items() if key not in configured_keys
    }
    if not missing:
        return authorization_url
    query.extend(missing.items())
    return urlunparse(parsed._replace(query=urlencode(query)))


class OAuthFlowParams(BaseModel):
    """Stateless inputs for the OAuth 2.0 authorization-code grant, decoupled
    from any storage model so integration OAuth and MCP known-provider OAuth
    can share the wire primitives below."""

    authorization_url: str
    token_url: str
    client_id: str
    client_secret: str | None = None
    # None: automatic (authenticate_token_request).
    token_endpoint_auth_method: OAuthTokenEndpointAuthMethod | None = None
    scopes: list[str] | None = None
    additional_params: dict[str, Any] | None = None


def validate_authorization_params(
    authorization_url: str,
    additional_params: Mapping[str, object] | None,
    *,
    owns_resource: bool = False,
    scope_param: str = "scope",
) -> None:
    """Reject flow-owned parameters in endpoint queries and configured extras."""
    if (
        scope_param in _PROTOCOL_AUTHORIZATION_PARAMS - {"scope"}
        or scope_param == "resource"
    ):
        raise ValueError("OAuth scope parameter conflicts with a protocol field")
    configured: dict[str, object] = dict(
        parse_qsl(urlparse(authorization_url).query, keep_blank_values=True)
    )
    configured.update(additional_params or {})
    protected = _PROTOCOL_AUTHORIZATION_PARAMS | {scope_param}
    if owns_resource:
        protected = protected | {"resource"}
    conflicts = protected.intersection(configured)
    if conflicts:
        raise ValueError(
            "OAuth authorization parameters cannot override: "
            + ", ".join(sorted(conflicts))
        )


def build_authorization_url(
    *,
    authorization_url: str,
    client_id: str,
    redirect_uri: str,
    state: str,
    scope: str | None = None,
    scope_param: str = "scope",
    additional_params: Mapping[str, object] | None = None,
    code_challenge: str | None = None,
    resource: str | None = None,
    owns_resource: bool = False,
) -> str:
    """Merge provider parameters without allowing overrides of protocol fields."""
    validate_authorization_params(
        authorization_url,
        additional_params,
        owns_resource=owns_resource or resource is not None,
        scope_param=scope_param,
    )
    parsed = urlparse(authorization_url)
    query: dict[str, object] = dict(additional_params or {})
    query.update(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": OAUTH_RESPONSE_TYPE_CODE,
            "state": state,
        }
    )
    if scope is not None:
        query[scope_param] = scope
    if code_challenge is not None:
        query["code_challenge"] = code_challenge
        query["code_challenge_method"] = OAUTH_PKCE_CHALLENGE_METHOD_S256
    if resource is not None:
        query["resource"] = resource
    existing = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key not in query
    ]
    return ensure_offline_access_auth_params(
        urlunparse(parsed._replace(query=urlencode([*existing, *query.items()])))
    )


def build_authorization_code_token_body(
    *,
    code: str,
    redirect_uri: str,
    client_id: str | None = None,
    code_verifier: str | None = None,
) -> dict[str, str]:
    """Build grant fields. ``authenticate_token_request`` adds the client
    secret."""
    body = {
        "grant_type": OAUTH_GRANT_TYPE_AUTHORIZATION_CODE,
        "code": code,
        "redirect_uri": redirect_uri,
    }
    if client_id is not None:
        body["client_id"] = client_id
    if code_verifier is not None:
        body["code_verifier"] = code_verifier
    return body


def token_endpoint_auth_method_for(
    supported: Collection[str] | None,
) -> OAuthTokenEndpointAuthMethod:
    """The method for the token endpoint methods that a server's metadata
    lists: HTTP Basic when the list has it and not the request body, else the
    request body. Most servers take the body, so it is the choice when the
    metadata lists both methods or none."""
    basic = OAuthTokenEndpointAuthMethod.CLIENT_SECRET_BASIC
    post = OAuthTokenEndpointAuthMethod.CLIENT_SECRET_POST
    if (
        supported is not None
        and basic.value in supported
        and post.value not in supported
    ):
        return basic
    return post


def authenticate_token_request(
    form: Mapping[str, str],
    *,
    configured: OAuthTokenEndpointAuthMethod | None,
    supported: Collection[str] | None = None,
    client_id: str | None,
    client_secret: str | None,
) -> tuple[dict[str, str], dict[str, str]]:
    """The form and the headers of a token request that authenticate a
    client whose registration names no method (RFC 6749 2.3.1). The method
    is the admin's choice, else ``token_endpoint_auth_method_for`` the
    server metadata. The form carries the client ID. A client without a
    secret sends no credentials: the form stays as it is."""
    if not client_id or not client_secret:
        return dict(form), {}
    method = configured or token_endpoint_auth_method_for(supported)
    if method is OAuthTokenEndpointAuthMethod.CLIENT_SECRET_BASIC:
        # RFC 6749 2.3.1 form-encodes the ID and the secret before Basic.
        credentials = f"{quote(client_id, safe='')}:{quote(client_secret, safe='')}"
        return (
            dict(form),
            {
                "Authorization": f"Basic {base64.b64encode(credentials.encode()).decode()}"
            },
        )
    return {**form, "client_secret": client_secret}, {}
