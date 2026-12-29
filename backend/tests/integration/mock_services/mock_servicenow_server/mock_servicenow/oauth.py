"""The mock instance's OAuth authorization server: `oauth_auth.do`,
`oauth_token.do` and `oauth_revoke_token.do`, and the bearer tokens that the
Table API accepts."""

import base64
import hashlib
import secrets
import threading
from datetime import datetime, timedelta

from pydantic import BaseModel

from .models import OAuthClient, now_utc

DEFAULT_SCOPE = "useraccount"


class OAuthError(Exception):
    def __init__(self, status: int, error: str, description: str) -> None:
        super().__init__(description)
        self.status = status
        self.error = error
        self.description = description


class AccessToken(BaseModel):
    user_name: str
    expires_at: datetime
    client_id: str | None = None
    refresh_token: str | None = None


class RefreshToken(BaseModel):
    user_name: str
    client_id: str
    scope: str
    expires_at: datetime
    revoked: bool = False


class AuthorizationCode(BaseModel):
    client_id: str
    redirect_uri: str
    user_name: str
    scope: str
    code_challenge: str | None = None


class TokenAnswer(BaseModel):
    access_token: str
    refresh_token: str | None = None
    scope: str
    token_type: str = "Bearer"
    expires_in: int


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


class OAuthServer:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.clients: dict[str, OAuthClient] = {}
            self.access_tokens: dict[str, AccessToken] = {}
            self.refresh_tokens: dict[str, RefreshToken] = {}
            self.codes: dict[str, AuthorizationCode] = {}
            # The user that the next sign-in picks with no login form.
            self.next_user: str | None = None

    def register_token(self, user_name: str, token: str, expires_in: int) -> None:
        with self.lock:
            self.access_tokens[token] = AccessToken(
                user_name=user_name,
                expires_at=now_utc() + timedelta(seconds=expires_in),
            )

    def user_for_token(self, token: str) -> str | None:
        with self.lock:
            record = self.access_tokens.get(token)
            if record is None or record.expires_at <= now_utc():
                return None
            return record.user_name

    def expire_access_token(self, token: str) -> bool:
        with self.lock:
            record = self.access_tokens.get(token)
            if record is None:
                return False
            record.expires_at = now_utc() - timedelta(seconds=1)
            return True

    def revoke_refresh_token(self, token: str) -> bool:
        with self.lock:
            record = self.refresh_tokens.get(token)
            if record is None:
                return False
            record.revoked = True
            return True

    def client_for_authorization(
        self, client_id: str, redirect_uri: str
    ) -> OAuthClient:
        client = self.clients.get(client_id)
        if client is None:
            raise OAuthError(400, "invalid_client", "Unknown client_id")
        if redirect_uri not in client.redirect_uris:
            raise OAuthError(400, "invalid_request", "redirect_uri is not registered")
        return client

    def issue_code(
        self,
        client: OAuthClient,
        redirect_uri: str,
        user_name: str,
        scope: str,
        code_challenge: str | None,
    ) -> str:
        if client.pkce_required and not code_challenge:
            raise OAuthError(400, "invalid_request", "code_challenge is required")
        code = secrets.token_urlsafe(24)
        with self.lock:
            self.codes[code] = AuthorizationCode(
                client_id=client.client_id,
                redirect_uri=redirect_uri,
                user_name=user_name,
                scope=scope or DEFAULT_SCOPE,
                code_challenge=code_challenge,
            )
        return code

    def authenticate_client(
        self, client_id: str | None, client_secret: str | None
    ) -> OAuthClient:
        client = self.clients.get(client_id or "")
        if client is None or not secrets.compare_digest(
            client.client_secret, client_secret or ""
        ):
            raise OAuthError(401, "invalid_client", "Client authentication failed")
        return client

    def _issue(
        self,
        client: OAuthClient,
        user_name: str,
        scope: str,
        refresh_token: str | None,
    ) -> TokenAnswer:
        access_token = secrets.token_urlsafe(32)
        self.access_tokens[access_token] = AccessToken(
            user_name=user_name,
            expires_at=now_utc() + timedelta(seconds=client.access_ttl_s),
            client_id=client.client_id,
            refresh_token=refresh_token,
        )
        return TokenAnswer(
            access_token=access_token,
            refresh_token=refresh_token,
            scope=scope,
            expires_in=client.access_ttl_s,
        )

    def _new_refresh_token(
        self, client: OAuthClient, user_name: str, scope: str
    ) -> str:
        token = secrets.token_urlsafe(32)
        self.refresh_tokens[token] = RefreshToken(
            user_name=user_name,
            client_id=client.client_id,
            scope=scope,
            expires_at=now_utc() + timedelta(seconds=client.refresh_ttl_s),
        )
        return token

    def exchange_code(
        self,
        client: OAuthClient,
        code: str,
        redirect_uri: str | None,
        code_verifier: str | None,
    ) -> TokenAnswer:
        with self.lock:
            grant = self.codes.pop(code, None)
            if grant is None or grant.client_id != client.client_id:
                raise OAuthError(400, "invalid_grant", "The code is not valid")
            if redirect_uri is not None and redirect_uri != grant.redirect_uri:
                raise OAuthError(400, "invalid_grant", "redirect_uri does not match")
            if grant.code_challenge is not None and (
                code_verifier is None
                or _pkce_challenge(code_verifier) != grant.code_challenge
            ):
                raise OAuthError(400, "invalid_grant", "code_verifier does not match")
            refresh = self._new_refresh_token(client, grant.user_name, grant.scope)
            return self._issue(client, grant.user_name, grant.scope, refresh)

    def refresh(self, client: OAuthClient, refresh_token: str) -> TokenAnswer:
        with self.lock:
            record = self.refresh_tokens.get(refresh_token)
            if (
                record is None
                or record.revoked
                or record.client_id != client.client_id
                or record.expires_at <= now_utc()
            ):
                # The shape a refresh after a revoke gets. [unverified against
                # a live instance: PDI test T9]
                raise OAuthError(401, "invalid_grant", "access_denied")
            next_refresh = refresh_token
            if client.rotate_refresh_tokens:
                record.revoked = True
                next_refresh = self._new_refresh_token(
                    client, record.user_name, record.scope
                )
            return self._issue(client, record.user_name, record.scope, next_refresh)

    def issue_password_grant(self, client: OAuthClient, user_name: str) -> TokenAnswer:
        with self.lock:
            refresh = self._new_refresh_token(client, user_name, DEFAULT_SCOPE)
            return self._issue(client, user_name, DEFAULT_SCOPE, refresh)

    def client_credentials(self, client: OAuthClient) -> TokenAnswer:
        if client.run_as_user is None:
            raise OAuthError(
                400, "unauthorized_client", "The client has no run-as user"
            )
        with self.lock:
            return self._issue(client, client.run_as_user, DEFAULT_SCOPE, None)

    def revoke(self, token: str) -> None:
        with self.lock:
            self.access_tokens.pop(token, None)
            refresh = self.refresh_tokens.get(token)
            if refresh is not None:
                refresh.revoked = True
