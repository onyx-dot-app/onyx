"""Tests for data-plane token generation and control plane request auth.

PyJWT (>=2.13) raises InvalidKeyError for an empty HMAC key, whereas earlier
versions silently signed with it. Callers only anticipate the ValueError that
signals a misconfigured secret, so an empty DATA_PLANE_SECRET must be treated
the same as unset.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ee.onyx.server.tenants import access, control_plane_api
from onyx.error_handling.exceptions import register_onyx_exception_handlers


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


_SECRET = "s" * 32
_API_KEY = "test-api-key"
_BODY = {"tenant_id": "tenant_abc", "dry_run": True}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(access, "DATA_PLANE_SECRET", _SECRET)
    monkeypatch.setattr(access, "EXPECTED_API_KEY", _API_KEY)
    app = FastAPI()
    register_onyx_exception_handlers(app)
    app.include_router(control_plane_api.router)
    return TestClient(app)


def _bearer(scope: str) -> str:
    token = jwt.encode(
        {"scope": scope, "exp": datetime.now(UTC) + timedelta(minutes=5)},
        _SECRET,
        algorithm=access.JWT_ALGORITHM,
    )
    return f"Bearer {token}"


def test_decommission_rejects_missing_api_key(client: TestClient) -> None:
    response = client.post(
        "/tenants/decommission",
        json=_BODY,
        headers={"Authorization": _bearer("tenant:decommission")},
    )
    assert response.status_code == 401


@pytest.mark.parametrize("route_scope", ["tenant:create", "tenant:decommission"])
def test_unset_api_key_rejects_empty_header(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, route_scope: str
) -> None:
    monkeypatch.setattr(access, "EXPECTED_API_KEY", "")
    path, body = (
        ("/tenants/product-gating/full-sync", {"gated_tenant_ids": []})
        if route_scope == "tenant:create"
        else ("/tenants/decommission", _BODY)
    )
    response = client.post(
        path,
        json=body,
        headers={"X-API-KEY": "", "Authorization": _bearer(route_scope)},
    )
    assert response.status_code == 401


def test_create_scope_routes_accept_create_scope(client: TestClient) -> None:
    with patch.object(control_plane_api, "overwrite_full_gated_set"):
        response = client.post(
            "/tenants/product-gating/full-sync",
            json={"gated_tenant_ids": []},
            headers={"X-API-KEY": _API_KEY, "Authorization": _bearer("tenant:create")},
        )
    assert response.status_code == 200
    assert response.json()["updated"] is True


def test_decommission_rejects_create_scope(client: TestClient) -> None:
    response = client.post(
        "/tenants/decommission",
        json=_BODY,
        headers={"X-API-KEY": _API_KEY, "Authorization": _bearer("tenant:create")},
    )
    assert response.status_code == 403


def test_create_scope_routes_reject_decommission_scope(client: TestClient) -> None:
    response = client.post(
        "/tenants/product-gating/full-sync",
        json={"gated_tenant_ids": []},
        headers={
            "X-API-KEY": _API_KEY,
            "Authorization": _bearer("tenant:decommission"),
        },
    )
    assert response.status_code == 403


def test_decommission_accepts_decommission_scope(client: TestClient) -> None:
    with patch.object(
        control_plane_api, "check_decommission_eligibility", return_value=None
    ):
        response = client.post(
            "/tenants/decommission",
            json=_BODY,
            headers={
                "X-API-KEY": _API_KEY,
                "Authorization": _bearer("tenant:decommission"),
            },
        )
    assert response.status_code == 200
    assert response.json() == {"status": "would_decommission", "reason": None}


def test_decommission_rejects_non_strict_body(client: TestClient) -> None:
    response = client.post(
        "/tenants/decommission",
        json={"tenant_id": "tenant_abc", "dry_run": "yes"},
        headers={
            "X-API-KEY": _API_KEY,
            "Authorization": _bearer("tenant:decommission"),
        },
    )
    assert response.status_code == 422
