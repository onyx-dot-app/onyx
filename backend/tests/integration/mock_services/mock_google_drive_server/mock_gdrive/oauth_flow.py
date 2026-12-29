"""Google's OAuth sign-in for one web client: the authorization endpoint, the
authorization code grant with PKCE, and refresh grants that a test can
revoke, expire or rotate.

The authorization endpoint has no login page. The test plays the browser and
the user at the consent screen: it names the account and the scopes the user
grants (``mock_email``, ``mock_grant``) or a refusal (``mock_deny``), and the
endpoint redirects back at once with a code.

A grant belongs to one (client, account). Its access tokens are the stateless
``mockat.`` tokens of auth.py with the grant ID in them, so the API checks
them against the grant: a revoked grant or an expire mark refuses them.
"""

import base64
import hashlib
import secrets
import threading
import time
from urllib.parse import urlencode

from pydantic import BaseModel, Field

from .auth import ACCESS_PREFIX, REFRESH_PREFIX, b64decode, b64encode
from .responses import MockResponse, json_response, oauth_error
from .settings import OAuthSettings

_CODE_LIFETIME_SECONDS = 600


class AuthorizeDecision(BaseModel):
    """Where the authorization endpoint sends the browser."""

    status: int
    location: str | None = None
    detail: str | None = None


class _PendingCode(BaseModel):
    client_id: str
    redirect_uri: str
    code_challenge: str | None
    code_challenge_method: str | None
    email: str
    scopes: list[str]
    offline: bool
    expires_at: float


class Grant(BaseModel):
    grant_id: str
    client_id: str
    email: str
    scopes: list[str]
    revoked: bool = False
    # Access tokens issued before this time answer 401.
    access_not_before: float = 0.0
    # The refresh tokens that still work. Rotation keeps only the newest.
    refresh_tokens: set[str] = Field(default_factory=set)


class AccountStats(BaseModel):
    code_exchanges: int = 0
    refreshes: int = 0
    refresh_failures: int = 0
    rotated_token_reuses: int = 0


class OAuthState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.codes: dict[str, _PendingCode] = {}
        self.grants: dict[str, Grant] = {}
        self._grant_by_account: dict[tuple[str, str], str] = {}
        self.authorize_requests: list[dict[str, str]] = []
        self.stats: dict[str, AccountStats] = {}
        self._token_faults_remaining = 0
        self._token_fault_status = 503
        # Refresh tokens that rotation replaced: a reuse is a client bug.
        self._rotated_out: set[str] = set()

    def reset(self) -> None:
        with self._lock:
            self.codes.clear()
            self.grants.clear()
            self._grant_by_account.clear()
            self.authorize_requests.clear()
            self.stats.clear()
            self._token_faults_remaining = 0
            self._rotated_out.clear()

    def _account_stats(self, email: str) -> AccountStats:
        return self.stats.setdefault(email, AccountStats())

    # -- test controls --------------------------------------------------

    def set_token_faults(self, count: int, status: int) -> None:
        with self._lock:
            self._token_faults_remaining = count
            self._token_fault_status = status

    def revoke(self, email: str) -> int:
        """The user removed the app's access: every token of the account
        stops working, and a refresh answers invalid_grant."""
        with self._lock:
            grants = [g for g in self.grants.values() if g.email == email]
            for grant in grants:
                grant.revoked = True
            return len(grants)

    def expire(self, email: str) -> int:
        """Every access token of the account stops working. Refresh works."""
        now = time.time()
        with self._lock:
            grants = [g for g in self.grants.values() if g.email == email]
            for grant in grants:
                grant.access_not_before = now
            return len(grants)

    def access_allowed(self, grant_id: str, issued_at: float) -> bool:
        grant = self.grants.get(grant_id)
        return (
            grant is not None
            and not grant.revoked
            and issued_at >= grant.access_not_before
        )

    # -- authorization endpoint -----------------------------------------

    def authorize(
        self, query: dict[str, str], known_emails: set[str], settings: OAuthSettings
    ) -> AuthorizeDecision:
        with self._lock:
            self.authorize_requests.append(dict(query))
        redirect_uri = query.get("redirect_uri")
        if query.get("client_id") != settings.client_id or not redirect_uri:
            # Google shows an error page and does not redirect.
            return AuthorizeDecision(status=400, detail="invalid_client")
        state = query.get("state", "")

        def back(params: dict[str, str]) -> AuthorizeDecision:
            if state:
                params["state"] = state
            separator = "&" if "?" in redirect_uri else "?"
            return AuthorizeDecision(
                status=302, location=f"{redirect_uri}{separator}{urlencode(params)}"
            )

        if query.get("response_type", "code") != "code":
            return back({"error": "unsupported_response_type"})
        if query.get("mock_deny"):
            return back({"error": query["mock_deny"]})
        email = query.get("mock_email", "")
        if email not in known_emails:
            return AuthorizeDecision(status=400, detail="mock_email is not a user")
        requested = query.get("scope", "").split()
        granted = requested
        if "mock_grant" in query:
            # Granular consent: the user leaves some scopes unchecked.
            allowed = set(query["mock_grant"].split())
            granted = [scope for scope in requested if scope in allowed]
        if query.get("include_granted_scopes") == "true":
            with self._lock:
                earlier = self._grant_by_account.get((settings.client_id, email))
                if earlier is not None and not self.grants[earlier].revoked:
                    granted = list(
                        dict.fromkeys([*self.grants[earlier].scopes, *granted])
                    )
        code = secrets.token_urlsafe(24)
        with self._lock:
            self.codes[code] = _PendingCode(
                client_id=settings.client_id,
                redirect_uri=redirect_uri,
                code_challenge=query.get("code_challenge"),
                code_challenge_method=query.get("code_challenge_method"),
                email=email,
                scopes=granted,
                offline=query.get("access_type") == "offline",
                expires_at=time.time() + _CODE_LIFETIME_SECONDS,
            )
        return back({"code": code, "scope": " ".join(granted)})

    # -- token endpoint -------------------------------------------------

    def handles(self, form: dict[str, str]) -> bool:
        """Whether the request is for this flow, not the stateless grants of
        auth.py (service accounts and the benchmark's OAuth credentials)."""
        grant_type = form.get("grant_type")
        if grant_type == "authorization_code":
            return True
        if grant_type == "refresh_token":
            payload = b64decode(
                form.get("refresh_token", "").removeprefix(REFRESH_PREFIX)
            )
            return bool(payload and "g" in payload)
        return False

    def token(
        self,
        form: dict[str, str],
        authorization: str | None,
        settings: OAuthSettings,
    ) -> MockResponse:
        with self._lock:
            if self._token_faults_remaining > 0:
                self._token_faults_remaining -= 1
                return oauth_error(
                    self._token_fault_status, "server_error", "Backend Error"
                )
        client = _client_credentials(form, authorization)
        if client != (settings.client_id, settings.client_secret):
            return oauth_error(401, "invalid_client", "The OAuth client was not found.")
        if form.get("grant_type") == "authorization_code":
            return self._exchange(form, settings)
        return self._refresh(form, settings)

    def _exchange(self, form: dict[str, str], settings: OAuthSettings) -> MockResponse:
        with self._lock:
            pending = self.codes.pop(form.get("code", ""), None)
        if pending is None or pending.expires_at < time.time():
            return oauth_error(400, "invalid_grant", "Malformed auth code.")
        if form.get("redirect_uri") != pending.redirect_uri:
            return oauth_error(400, "redirect_uri_mismatch", "Bad Request")
        if pending.code_challenge is not None and not _pkce_matches(
            pending.code_challenge,
            pending.code_challenge_method,
            form.get("code_verifier", ""),
        ):
            return oauth_error(400, "invalid_grant", "Invalid code verifier.")
        with self._lock:
            key = (pending.client_id, pending.email)
            grant_id = self._grant_by_account.get(key)
            grant = self.grants.get(grant_id) if grant_id else None
            if grant is None or grant.revoked:
                grant = Grant(
                    grant_id=secrets.token_hex(8),
                    client_id=pending.client_id,
                    email=pending.email,
                    scopes=pending.scopes,
                )
                self.grants[grant.grant_id] = grant
                self._grant_by_account[key] = grant.grant_id
            else:
                grant.scopes = pending.scopes
            self._account_stats(pending.email).code_exchanges += 1
            refresh_token = self._new_refresh_token(grant) if pending.offline else None
        return self._issue(grant, grant.scopes, refresh_token, settings)

    def _refresh(self, form: dict[str, str], settings: OAuthSettings) -> MockResponse:
        presented = form.get("refresh_token", "")
        payload = b64decode(presented.removeprefix(REFRESH_PREFIX)) or {}
        with self._lock:
            grant = self.grants.get(str(payload.get("g")))
            email = grant.email if grant else str(payload.get("e", ""))
            stats = self._account_stats(email)
            if presented in self._rotated_out:
                stats.rotated_token_reuses += 1
            if grant is None or grant.revoked or presented not in grant.refresh_tokens:
                stats.refresh_failures += 1
                return oauth_error(
                    400, "invalid_grant", "Token has been expired or revoked."
                )
            requested = form.get("scope", "").split()
            if not set(requested) <= set(grant.scopes):
                stats.refresh_failures += 1
                return oauth_error(
                    400, "invalid_scope", "Some requested scopes were not granted."
                )
            stats.refreshes += 1
            refresh_token = None
            if settings.rotate_refresh_tokens:
                grant.refresh_tokens.discard(presented)
                self._rotated_out.add(presented)
                refresh_token = self._new_refresh_token(grant)
        return self._issue(grant, requested or grant.scopes, refresh_token, settings)

    def _new_refresh_token(self, grant: Grant) -> str:
        token = REFRESH_PREFIX + b64encode(
            {
                "e": grant.email,
                "s": grant.scopes,
                "g": grant.grant_id,
                "n": secrets.token_hex(6),
            }
        )
        grant.refresh_tokens.add(token)
        return token

    @staticmethod
    def _issue(
        grant: Grant,
        scopes: list[str],
        refresh_token: str | None,
        settings: OAuthSettings,
    ) -> MockResponse:
        now = time.time()
        lifetime = settings.access_token_lifetime_s
        access_token = ACCESS_PREFIX + b64encode(
            {
                "e": grant.email,
                "s": scopes,
                "x": int(now) + lifetime,
                "g": grant.grant_id,
                "i": now,
            }
        )
        body: dict[str, object] = {
            "access_token": access_token,
            "expires_in": lifetime,
            "token_type": "Bearer",
            "scope": " ".join(scopes),
        }
        if refresh_token is not None:
            body["refresh_token"] = refresh_token
        return json_response(200, body)


def _client_credentials(
    form: dict[str, str], authorization: str | None
) -> tuple[str, str] | None:
    if authorization and authorization.lower().startswith("basic "):
        try:
            decoded = base64.b64decode(authorization[6:].strip()).decode()
        except ValueError:
            return None
        client_id, _, secret = decoded.partition(":")
        return client_id, secret
    if "client_id" in form:
        return form["client_id"], form.get("client_secret", "")
    return None


def _pkce_matches(challenge: str, method: str | None, verifier: str) -> bool:
    if (method or "plain") == "plain":
        return secrets.compare_digest(challenge, verifier)
    digest = hashlib.sha256(verifier.encode()).digest()
    expected = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return secrets.compare_digest(challenge, expected)
