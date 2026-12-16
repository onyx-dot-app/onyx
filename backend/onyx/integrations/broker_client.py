"""Server-to-server client for an operator-enrolled Workspace installation."""

import base64
import hashlib
import hmac
import secrets
import time
from typing import Literal

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

_BROKER = "https://oauth.onyx.app"


class BrokerUnavailable(Exception):
    """Transient failure. Keep the current grant."""


class PaidAccessRequired(Exception):
    """The broker denied this installation's paid entitlement."""


class BrokerRejected(Exception):
    """Invalid request or a connection that needs authorization again."""


class BrokerClient(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)
    tenant_id: str
    origin: str
    key: Ed25519PrivateKey = Field(repr=False, exclude=True)
    transport: httpx.BaseTransport | None = Field(
        default=None, exclude=True, repr=False
    )

    @property
    def thumbprint(self) -> str:
        digest = hashlib.sha256(self.key.public_key().public_bytes_raw()).digest()
        return base64.urlsafe_b64encode(digest).decode().rstrip("=")


class _Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(pattern=r"^https://oauth\.onyx\.app/connect/[a-zA-Z0-9_-]{43}$")


class BrokerGrant(BaseModel):
    """Persist the sealed credential only in the local connection secret."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    grant_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{43}$")
    credential: SecretStr = Field(
        exclude=True, repr=False, min_length=4, max_length=4608
    )
    access_token: SecretStr = Field(exclude=True, repr=False, min_length=1)
    expires_at: int
    scopes: tuple[str, ...]


def _post(
    client: BrokerClient,
    action: Literal["start", "redeem", "activate", "refresh", "release"],
    payload: dict[str, str | list[str]],
    *,
    license_data: str | None = None,
) -> bytes:
    url = f"{_BROKER}/v1/{action}"
    now = int(time.time())
    headers: dict[str, object] = {"kid": client.thumbprint}
    if action == "start" and license_data:
        message = "\n".join(
            (
                "onyx-google-enroll-v1",
                client.tenant_id,
                client.origin,
                client.thumbprint,
                str(now),
            )
        )
        headers["enroll"] = {
            "tenant_id": client.tenant_id,
            "origin": client.origin,
            "public_key": base64.b64encode(
                client.key.public_key().public_bytes_raw()
            ).decode(),
            "issued": now,
            "proof": hmac.digest(
                license_data.encode(), message.encode(), "sha256"
            ).hex(),
        }
    proof = jwt.encode(
        {
            "iss": client.tenant_id,
            "origin": client.origin,
            "aud": url,
            "iat": now,
            "exp": now + 60,
            "jti": secrets.token_urlsafe(32),
            "payload": payload,
        },
        client.key,
        algorithm="EdDSA",
        headers=headers,
    )
    try:
        with httpx.Client(
            transport=client.transport, timeout=20, follow_redirects=False
        ) as http:
            response = http.post(
                url, content=proof, headers={"Content-Type": "application/jwt"}
            )
    except httpx.HTTPError:
        raise BrokerUnavailable from None
    if response.status_code == 403:
        raise PaidAccessRequired
    if response.status_code in (400, 401):
        raise BrokerRejected
    if response.status_code != (204 if action in ("activate", "release") else 200):
        raise BrokerUnavailable
    return response.content


def start(
    client: BrokerClient,
    *,
    products: frozenset[str],
    state: str,
    challenge: str,
    license_data: str | None = None,
) -> str:
    raw = _post(
        client,
        "start",
        {"products": sorted(products), "state": state, "challenge": challenge},
        license_data=license_data,
    )
    try:
        return _Start.model_validate_json(raw, strict=True).url
    except ValidationError:
        raise BrokerUnavailable from None


def _grant(raw: bytes, expected: frozenset[str]) -> BrokerGrant:
    try:
        grant = BrokerGrant.model_validate_json(raw, strict=True)
    except ValidationError:
        raise BrokerUnavailable from None
    if (
        not grant.credential.get_secret_value().startswith("v1.")
        or grant.expires_at <= time.time()
        or set(grant.scopes) != expected | {"openid"}
    ):
        raise BrokerRejected
    return grant


def redeem(
    client: BrokerClient, *, ticket: str, verifier: str, scopes: frozenset[str]
) -> BrokerGrant:
    return _grant(
        _post(client, "redeem", {"ticket": ticket, "verifier": verifier}), scopes
    )


def activate(client: BrokerClient, grant_id: str) -> None:
    _post(client, "activate", {"grant_id": grant_id})


def refresh(
    client: BrokerClient, grant_id: str, *, credential: str, scopes: frozenset[str]
) -> BrokerGrant:
    result = _grant(
        _post(client, "refresh", {"grant_id": grant_id, "credential": credential}),
        scopes,
    )
    if result.grant_id != grant_id:
        raise BrokerRejected
    return result


def release(client: BrokerClient, grant_id: str) -> None:
    _post(client, "release", {"grant_id": grant_id})
