"""Hardened OIDC client for multi-IdP SSO, plus the logging of token-exchange
failures. Two guarantees on top of the stock client: the email claim is
trusted only when the IdP marks it verified, and the discovery document's
issuer must own the configured discovery URL, so one provider's tokens cannot
be replayed against another provider's callback (OIDC mix-up defense)."""

from contextlib import AbstractAsyncContextManager as AsyncContextManager
from typing import Literal
from urllib.parse import unquote, urlsplit

import httpx
from httpx_oauth.clients.openid import BASE_SCOPES, OpenID
from httpx_oauth.exceptions import GetIdEmailError
from httpx_oauth.oauth2 import GetAccessTokenError, OAuth2Token

from onyx.server.security.models import outbound_ssrf_params
from onyx.server.security.store import get_security_settings
from onyx.utils.logger import format_error_for_logging, setup_logger
from onyx.utils.url import SSRFException, SSRFGuardAsyncClient

logger = setup_logger()

_TOKEN_ERROR_SNIPPET_CHARS = 1000
# RFC 6749 token error fields. Anything else in the body (or a non-JSON body)
# can reflect request material or carry PII, so it is never logged verbatim.
_OAUTH_ERROR_FIELDS = ("error", "error_description", "error_uri")


def _error_body_summary(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except Exception:
        return f"unparseable body ({len(response.content)} bytes)"
    if not isinstance(payload, dict):
        return f"non-object JSON body ({len(response.content)} bytes)"
    fields = {k: payload[k] for k in _OAUTH_ERROR_FIELDS if k in payload}
    if not fields:
        return f"no RFC 6749 error fields (keys={sorted(payload)[:10]})"
    return repr(fields)


def log_token_exchange_failure(error: GetAccessTokenError) -> None:
    """The IdP names the rejection (invalid_grant, invalid_client, ...) only in
    the token response body, which must stay out of the client-facing error.
    A malformed non-error response is the token payload itself, so only an
    error body is summarized."""
    detail = format_error_for_logging(error)
    if error.response is not None and error.response.is_error:
        summary = _error_body_summary(error.response)[:_TOKEN_ERROR_SNIPPET_CHARS]
        detail = f"{detail} response={summary}"
    logger.warning("Token exchange with the IdP failed: %s", detail)


def is_authorization_code_rejected(error: GetAccessTokenError) -> bool:
    """Whether the IdP refused the code itself. Any other failure (an outage, a
    wrong client secret or redirect URI) is not the caller's to correct."""
    if error.response is None or not error.response.is_client_error:
        return False
    try:
        payload = error.response.json()
    except ValueError:
        return False
    return isinstance(payload, dict) and payload.get("error") in (
        "invalid_grant",
        "invalid_request",
    )


class OpenIDConfigurationIssuerMismatch(ValueError):
    """The discovery document's issuer does not own the configured URL."""


def _fully_decoded(path: str) -> tuple[str, bool]:
    """Percent-decode until the string stops changing, so N-times-encoded input
    collapses to its real form before validation. Returns (decoded, converged).
    The loop is bounded to avoid a pathological input. A path that has not
    stabilized within the bound is treated as hostile and the caller fails
    closed rather than validating a still-encoded string."""
    for _ in range(8):
        once = unquote(path)
        if once == path:
            return path, True
        path = once
    return path, False


def validate_issuer_owns_config_url(
    issuer: str | None, openid_configuration_endpoint: str
) -> None:
    """Per OIDC Discovery, the configuration document lives directly under the
    issuer's own URL. Compare scheme and host exactly and require a path
    boundary, so a look-alike host (issuer.attacker.com) cannot pass. Relative
    path segments are rejected outright, otherwise `issuer/../evil` would clear
    the prefix test yet resolve outside the issuer path on the same host. The
    path is decoded to a fixed point first, so single- or multiply-encoded
    traversal (%2e, %252e, ...) is caught regardless of how many times a server
    might decode it. A document that fails this is misconfigured or an
    impersonation attempt."""
    if not issuer:
        raise OpenIDConfigurationIssuerMismatch("discovery document has no issuer")

    iss = urlsplit(issuer)
    cfg = urlsplit(openid_configuration_endpoint)
    decoded_path, converged = _fully_decoded(cfg.path)
    has_relative_segment = not converged or any(
        segment in (".", "..") for segment in decoded_path.split("/")
    )
    issuer_path = iss.path.rstrip("/")
    same_origin = (iss.scheme.lower(), iss.netloc.lower()) == (
        cfg.scheme.lower(),
        cfg.netloc.lower(),
    )
    path_owned = cfg.path == issuer_path or cfg.path.startswith(issuer_path + "/")
    if (
        not iss.scheme
        or not iss.netloc
        or not same_origin
        or has_relative_segment
        or not path_owned
    ):
        raise OpenIDConfigurationIssuerMismatch(
            f"OpenID discovery document issuer {issuer!r} does not own "
            f"the configured endpoint {openid_configuration_endpoint!r}"
        )


class VerifiedEmailOpenID(OpenID):
    """OpenID client that guards the email claim. Any present email_verified
    value other than true is rejected, since a mutable, unverified email
    claim is exactly the nOAuth account-takeover vector. An absent claim
    (optional per OIDC and omitted by some IdPs such as Microsoft Entra ID)
    is tolerated unless require_verified_email opts this provider into
    requiring it. A response with no email at all is passed through
    unchanged and rejected by the login flow's existing no-email handling."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        openid_configuration_endpoint: str,
        name: str = "openid",
        base_scopes: list[str] | None = BASE_SCOPES,
        require_verified_email: bool = False,
    ):
        super().__init__(
            client_id,
            client_secret,
            openid_configuration_endpoint,
            name=name,
            base_scopes=base_scopes,
        )
        self.require_verified_email = require_verified_email
        validate_issuer_owns_config_url(
            self.openid_configuration.get("issuer"), openid_configuration_endpoint
        )

    async def get_authorization_url(
        self,
        redirect_uri: str,
        state: str | None = None,
        scope: list[str] | None = None,
        code_challenge: str | None = None,
        code_challenge_method: Literal["plain", "S256"] | None = None,
        extras_params: dict[str, str] | None = None,
    ) -> str:
        """httpx-oauth always appends `?{params}`. Some IdPs advertise an
        authorize endpoint that already has a query (Azure AD B2C: `?p=<policy>`
        when discovered via the issuer-owned URL), so join with `&` instead."""
        url = await super().get_authorization_url(
            redirect_uri,
            state=state,
            scope=scope,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            extras_params=extras_params,
        )
        if "?" not in self.authorize_endpoint:
            return url
        params = url.removeprefix(f"{self.authorize_endpoint}?")
        return f"{self.authorize_endpoint}&{params}"

    def get_httpx_client(self) -> AsyncContextManager[httpx.AsyncClient]:
        """Token, userinfo and revocation requests reach only addresses the SSRF
        Protection setting allows, the same bound the discovery URL is held to."""
        return SSRFGuardAsyncClient(
            outbound_ssrf_params(get_security_settings().ssrf_protection_level)
        )

    @property
    def expected_issuer(self) -> str:
        """The issuer this client is pinned to, for callers that validate
        tokens or store per-provider metadata."""
        return str(self.openid_configuration["issuer"])

    async def get_access_token(
        self, code: str, redirect_uri: str, code_verifier: str | None = None
    ) -> OAuth2Token:
        try:
            return await super().get_access_token(code, redirect_uri, code_verifier)
        except SSRFException as e:
            raise GetAccessTokenError(
                "The token endpoint names an address Onyx does not connect to"
            ) from e

    async def get_id_email(self, token: str) -> tuple[str, str | None]:
        async with self.get_httpx_client() as client:
            try:
                response = await client.get(
                    self.openid_configuration["userinfo_endpoint"],
                    headers={
                        **self.request_headers,
                        "Authorization": f"Bearer {token}",
                    },
                )
            except SSRFException as e:
                raise GetIdEmailError(
                    "The userinfo endpoint names an address Onyx does not connect to"
                ) from e

            if response.status_code >= 400:
                raise GetIdEmailError(response=response)

            # A malformed userinfo body must surface as a controlled login
            # rejection, not a raw JSON/attribute error out of the callback.
            try:
                data = response.json()
            except ValueError as e:
                raise GetIdEmailError(
                    "Userinfo response was not valid JSON", response=response
                ) from e
            if not isinstance(data, dict):
                raise GetIdEmailError(
                    "Userinfo response was not a JSON object", response=response
                )

            sub = data.get("sub")
            if not isinstance(sub, str) or not sub:
                raise GetIdEmailError(
                    "Userinfo response missing a string 'sub'", response=response
                )

            email = data.get("email")
            if email is not None and not isinstance(email, str):
                raise GetIdEmailError(
                    "Userinfo 'email' was not a string", response=response
                )
            email_verified = data.get("email_verified")
            if email is not None and email_verified is not True:
                if email_verified is False:
                    raise GetIdEmailError(
                        "Identity provider marked the email as unverified",
                        response=response,
                    )
                # Only a genuinely absent claim is tolerable. Any present
                # value, including null or a stringly-typed one, rejects.
                if "email_verified" in data or self.require_verified_email:
                    raise GetIdEmailError(
                        "Identity provider did not mark the email as verified",
                        response=response,
                    )

            return sub, email
