"""Tests for data-plane token generation and the control-plane auth check.

PyJWT (>=2.13) raises InvalidKeyError for an empty HMAC key, whereas earlier
versions silently signed with it. Callers only anticipate the ValueError that
signals a misconfigured secret, so an empty DATA_PLANE_SECRET must be treated
the same as unset.
"""

import asyncio

import jwt
import pytest
from fastapi import Request

from ee.onyx.server.tenants import access
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError


@pytest.mark.parametrize("secret", [None, ""])
def test_generate_data_plane_token_rejects_missing_secret(
    monkeypatch: pytest.MonkeyPatch, secret: str | None
) -> None:
    monkeypatch.setattr(access, "DATA_PLANE_SECRET", secret)
    with pytest.raises(ValueError, match="DATA_PLANE_SECRET is not set"):
        access.generate_data_plane_token()


def test_generate_data_plane_token_signs_with_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "x" * 32  # >= 32 bytes to satisfy PyJWT's HMAC length check
    monkeypatch.setattr(access, "DATA_PLANE_SECRET", secret)
    token = access.generate_data_plane_token()
    payload = jwt.decode(token, secret, algorithms=[access.JWT_ALGORITHM])
    assert payload["scope"] == "api_access"


def _control_plane_request(api_key: str | None, token: str | None) -> Request:
    headers: list[tuple[bytes, bytes]] = []
    if api_key is not None:
        headers.append((b"x-api-key", api_key.encode("latin-1")))
    if token is not None:
        headers.append((b"authorization", f"Bearer {token}".encode("latin-1")))
    return Request({"type": "http", "headers": headers})


def _control_plane_token(secret: str) -> str:
    return jwt.encode(
        {"scope": "tenant:create"}, secret, algorithm=access.JWT_ALGORITHM
    )


@pytest.mark.parametrize(
    ("expected_api_key", "data_plane_secret"),
    [("", "x" * 32), ("api-key", ""), ("", "")],
)
def test_control_plane_dep_fails_closed_when_unconfigured(
    monkeypatch: pytest.MonkeyPatch, expected_api_key: str, data_plane_secret: str
) -> None:
    monkeypatch.setattr(access, "EXPECTED_API_KEY", expected_api_key)
    monkeypatch.setattr(access, "DATA_PLANE_SECRET", data_plane_secret)
    # A token signed with the configured secret, so only the empty value can refuse it.
    token = _control_plane_token(data_plane_secret or "y" * 32)
    request = _control_plane_request(expected_api_key, token)
    with pytest.raises(OnyxError) as exc_info:
        asyncio.run(access.control_plane_dep(request))
    assert exc_info.value.error_code == OnyxErrorCode.UNAUTHENTICATED


@pytest.mark.parametrize("api_key", [None, "", "wrong-key", "api-key\u00e9"])
def test_control_plane_dep_rejects_wrong_api_key(
    monkeypatch: pytest.MonkeyPatch, api_key: str | None
) -> None:
    secret = "x" * 32
    monkeypatch.setattr(access, "EXPECTED_API_KEY", "api-key")
    monkeypatch.setattr(access, "DATA_PLANE_SECRET", secret)
    request = _control_plane_request(api_key, _control_plane_token(secret))
    with pytest.raises(OnyxError) as exc_info:
        asyncio.run(access.control_plane_dep(request))
    assert exc_info.value.error_code == OnyxErrorCode.UNAUTHENTICATED


@pytest.mark.parametrize("api_key", ["api-key", "api-key\u00e9"])
def test_control_plane_dep_accepts_valid_credentials(
    monkeypatch: pytest.MonkeyPatch, api_key: str
) -> None:
    secret = "x" * 32
    monkeypatch.setattr(access, "EXPECTED_API_KEY", api_key)
    monkeypatch.setattr(access, "DATA_PLANE_SECRET", secret)
    request = _control_plane_request(api_key, _control_plane_token(secret))
    asyncio.run(access.control_plane_dep(request))
