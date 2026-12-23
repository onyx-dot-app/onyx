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
from onyx.email import sender
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError, register_onyx_exception_handlers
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


@pytest.fixture
def send(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    send = MagicMock()
    monkeypatch.setattr(sender, "send_rendered_email", send)
    return send


def test_the_email_grant_sends(client: TestClient, send: MagicMock) -> None:
    response = client.post("/control-plane/emails", json=EXPIRY, headers=_headers())

    assert (response.status_code, response.json()) == (200, {"outcome": "sent"})
    send.assert_called_once()


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        pytest.param({"scope": "tenant:create"}, 403, id="tenant-grant"),
        pytest.param({"api_key": "wrong"}, 401, id="wrong-key"),
    ],
)
def test_no_other_caller_sends(
    client: TestClient, send: MagicMock, headers: dict[str, str], status: int
) -> None:
    response = client.post(
        "/control-plane/emails", json=EXPIRY, headers=_headers(**headers)
    )

    assert response.status_code == status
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


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (OnyxErrorCode.NOT_FOUND, 404),
        (OnyxErrorCode.USER_NOT_FOUND, 404),
        (OnyxErrorCode.INVALID_INPUT, 400),
        (OnyxErrorCode.SERVICE_UNAVAILABLE, 503),
        (OnyxErrorCode.BAD_GATEWAY, 502),
    ],
)
def test_each_refusal_keeps_its_status(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    error: OnyxErrorCode,
    status: int,
) -> None:
    def refuse(_request: object) -> None:
        raise OnyxError(error, "no")

    monkeypatch.setattr(control_plane_api, "send", refuse)

    response = client.post("/control-plane/emails", json=EXPIRY, headers=_headers())

    assert response.status_code == status
