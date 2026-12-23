"""POST /control-plane/emails: only the control plane's email grant reaches it,
and each answer is the status the control plane acts on."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import jwt
import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

from ee.onyx.email.control_plane import sending
from ee.onyx.server.tenants import access, control_plane_api
from onyx.error_handling.exceptions import register_onyx_exception_handlers
from onyx.main import validation_exception_handler

SECRET = "data-plane-secret-" + "s" * 32
API_KEY = "api-key"
EXPIRY = {
    "key": "license_expiry",
    "recipient": "owner@example.org",
    "stage": "t_30d",
    "expires_at": "2027-01-20T00:00:00Z",
}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(access, "DATA_PLANE_SECRET", SECRET)
    monkeypatch.setattr(access, "EXPECTED_API_KEY", API_KEY)
    monkeypatch.setattr(sending, "EMAIL_CONFIGURED", True)
    app = FastAPI()
    register_onyx_exception_handlers(app)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.include_router(control_plane_api.email_router)
    return TestClient(app)


def _headers(scope: str = "email:send", api_key: str = API_KEY) -> dict[str, str]:
    token = jwt.encode(
        {"scope": scope, "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
        SECRET,
        algorithm=access.JWT_ALGORITHM,
    )
    return {"Authorization": f"Bearer {token}", "X-API-KEY": api_key}


def test_the_email_grant_sends(client: TestClient, send: MagicMock) -> None:
    response = client.post("/control-plane/emails", json=EXPIRY, headers=_headers())

    assert (response.status_code, response.json()) == (200, {"outcome": "sent"})
    send.assert_called_once()


def test_a_token_for_the_tenant_routes_cannot_send(
    client: TestClient, send: MagicMock
) -> None:
    response = client.post(
        "/control-plane/emails", json=EXPIRY, headers=_headers(scope="tenant:create")
    )

    assert response.status_code == 403
    send.assert_not_called()


def test_a_malformed_request_is_refused_without_its_body(client: TestClient) -> None:
    body = {
        "key": "license_delivery",
        "recipient": "not-an-address",
        "license_data": "c2VjcmV0LWxpY2Vuc2U=",
    }

    with patch("onyx.main.logger") as logger:
        response = client.post("/control-plane/emails", json=body, headers=_headers())

    assert response.status_code == 422
    assert "c2VjcmV0LWxpY2Vuc2U=" not in response.text
    assert "c2VjcmV0LWxpY2Vuc2U=" not in str(logger.mock_calls)
