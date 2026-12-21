"""Emails the control plane asks for: each one renders in the email layout, a
workspace email goes once per person and respects an opt-out, and the reply
says whether asking again can help."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import TypeAdapter, ValidationError

from ee.onyx.server.tenants import access, control_plane_api, control_plane_emails
from ee.onyx.server.tenants.control_plane_emails import (
    FOUNDER_FEEDBACK_KEY,
    founder_feedback_email,
    send_control_plane_email,
)
from ee.onyx.server.tenants.models import (
    ControlPlaneEmailOutcome,
    ControlPlaneEmailRequest,
    ControlPlaneEmailResponse,
)
from ee.onyx.utils import license_notifications
from ee.onyx.utils.license_expiry import ExpiryWarningStage, get_grace_days_remaining
from ee.onyx.utils.license_notifications import build_license_copy
from onyx.auth import email_utils
from onyx.error_handling.exceptions import register_onyx_exception_handlers
from onyx.server.features.email_layout import branding
from onyx.server.features.email_layout.branding import onyx_branding
from onyx.server.features.lifecycle_emails import engine, unsubscribe
from onyx.server.features.lifecycle_emails.engine import DAY
from onyx.server.features.lifecycle_emails.sent_record import (
    claim,
    load_sent_record,
    opt_out,
)
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR
from tests.unit.fakes import fake_sent_records

TENANT = "tenant_00000000-0000-0000-0000-000000000001"
LINK = "https://cal.example.com/chris"
NOW = datetime.now(timezone.utc)
FOUNDER = {
    "key": "founder_feedback",
    "recipient": "ada@acme.com",
    "tenant_id": TENANT,
    "calendar_link": LINK,
}
LICENSE = {
    "key": "license_expiry",
    "recipient": "ada@acme.com",
    "stage": "t_30d",
    "expires_at": "2027-01-20T00:00:00+00:00",
}
REQUESTS: TypeAdapter[ControlPlaneEmailRequest] = TypeAdapter(ControlPlaneEmailRequest)


def _request(body: dict[str, Any], **change: str) -> ControlPlaneEmailRequest:
    return REQUESTS.validate_python({**body, **change})


@pytest.fixture(autouse=True)
def email_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(control_plane_emails, "EMAIL_CONFIGURED", True)


@pytest.mark.parametrize(
    ("outcome", "retry"),
    [
        (ControlPlaneEmailOutcome.SENT, False),
        (ControlPlaneEmailOutcome.ALREADY_SENT, False),
        (ControlPlaneEmailOutcome.OPTED_OUT, False),
        (ControlPlaneEmailOutcome.TOO_SOON, True),
        (ControlPlaneEmailOutcome.NO_USER, False),
        (ControlPlaneEmailOutcome.TENANT_NOT_FOUND, False),
        (ControlPlaneEmailOutcome.NOT_CONFIGURED, True),
        (ControlPlaneEmailOutcome.SEND_FAILED, True),
    ],
)
def test_only_a_passing_problem_asks_for_a_retry(
    outcome: ControlPlaneEmailOutcome, retry: bool
) -> None:
    assert ControlPlaneEmailResponse(outcome=outcome).retry is retry


@pytest.mark.parametrize(
    ("body", "change"),
    [
        (LICENSE, {"stage": "none"}),
        (LICENSE, {"key": "payment_reminder"}),
        (LICENSE, {"recipient": "not-an-address"}),
        (LICENSE, {"tenant_id": TENANT}),
        (FOUNDER, {"tenant_id": "public"}),
        (FOUNDER, {"calendar_link": "javascript:alert(1)"}),
    ],
    ids=[
        "no-stage",
        "unknown-email",
        "bad-address",
        "extra-field",
        "not-a-workspace",
        "not-a-web-link",
    ],
)
def test_a_malformed_request_is_rejected(
    body: dict[str, Any], change: dict[str, str]
) -> None:
    with pytest.raises(ValidationError):
        _request(body, **change)


def test_no_email_goes_without_a_sender(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(control_plane_emails, "EMAIL_CONFIGURED", False)

    with patch.object(license_notifications, "send_rendered_email") as send:
        response = send_control_plane_email(_request(LICENSE))

    assert response.outcome == ControlPlaneEmailOutcome.NOT_CONFIGURED
    send.assert_not_called()


class TestFounderEmail:
    def test_has_the_calendar_button_and_can_be_stopped(self) -> None:
        email = founder_feedback_email(LINK)
        rendered = email.render({}, onyx_branding(), "ada@acme.com")

        assert email.optional
        assert rendered.subject == "Quick feedback request from Onyx's founder"
        assert f'href="{LINK}"' in rendered.html
        assert f"Pick a time: {LINK}" in rendered.text
        assert "Thanks again,\nChris" in rendered.text
        assert "an Onyx workspace was created with this address" in rendered.text

    def test_a_link_with_braces_is_kept_as_given(self) -> None:
        link = "https://cal.example.com/{chris}"

        rendered = founder_feedback_email(link).render({}, onyx_branding(), "a@b.co")

        assert f"Pick a time: {link}" in rendered.text


class TestLicenseExpiry:
    @pytest.mark.parametrize(
        ("stage", "expires_at"),
        [
            (ExpiryWarningStage.T_30D, NOW + timedelta(days=30)),
            (ExpiryWarningStage.T_14D, NOW + timedelta(days=14)),
            (ExpiryWarningStage.T_1D, NOW + timedelta(days=1)),
            (ExpiryWarningStage.GRACE, NOW - timedelta(days=2)),
        ],
    )
    def test_each_stage_sends_the_admins_copy_with_its_own_reason(
        self, stage: ExpiryWarningStage, expires_at: datetime
    ) -> None:
        with patch.object(license_notifications, "send_rendered_email") as send:
            response = send_control_plane_email(
                _request(LICENSE, stage=stage.value, expires_at=expires_at.isoformat())
            )

        heading, message, subject = build_license_copy(
            stage, expires_at, get_grace_days_remaining(expires_at)
        )
        recipient, rendered = send.call_args.args
        assert response.outcome == ControlPlaneEmailOutcome.SENT
        assert recipient == "ada@acme.com"
        assert rendered.subject == subject
        assert heading in rendered.text and message in rendered.text
        assert "this address registered an Onyx license" in rendered.text
        assert rendered.images == onyx_branding().images()
        assert rendered.unsubscribe_url is None

    def test_a_failed_send_asks_for_a_retry(self) -> None:
        with patch.object(
            license_notifications,
            "send_rendered_email",
            side_effect=ConnectionError("smtp down"),
        ):
            response = send_control_plane_email(_request(LICENSE))

        assert response.outcome == ControlPlaneEmailOutcome.SEND_FAILED


class TestWorkspaceEmail:
    @pytest.fixture
    def user(self) -> MagicMock:
        return MagicMock(id=uuid4(), email="ada@acme.com")

    @pytest.fixture
    def workspace(self, monkeypatch: pytest.MonkeyPatch, user: MagicMock) -> None:
        """One workspace, holding ``user``, with sent records in memory."""
        fake_sent_records(monkeypatch)

        @contextmanager
        def session(*, tenant_id: str | None) -> Iterator[MagicMock]:
            assert tenant_id == TENANT
            yield MagicMock()

        monkeypatch.setattr(
            control_plane_emails, "tenant_schema_exists", lambda _: True
        )
        monkeypatch.setattr(control_plane_emails, "get_session_with_tenant", session)
        monkeypatch.setattr(
            control_plane_emails, "get_user_by_email", lambda _email, _db: user
        )

    @pytest.fixture
    def send(self, workspace: None) -> Iterator[MagicMock]:  # noqa: ARG002
        with patch.object(engine, "send_lifecycle_email") as send_lifecycle_email:
            yield send_lifecycle_email

    def test_goes_once(self, send: MagicMock, user: MagicMock) -> None:
        first = send_control_plane_email(_request(FOUNDER))
        again = send_control_plane_email(_request(FOUNDER))

        assert first.outcome == ControlPlaneEmailOutcome.SENT
        assert again.outcome == ControlPlaneEmailOutcome.ALREADY_SENT
        recipient, email, fields, user_id = send.call_args.args
        assert (recipient, email.key, fields, user_id) == (
            "ada@acme.com",
            FOUNDER_FEEDBACK_KEY,
            {},
            user.id,
        )
        assert send.call_count == 1

    def test_an_opt_out_stops_it(self, send: MagicMock, user: MagicMock) -> None:
        opt_out(user.id, NOW)

        response = send_control_plane_email(_request(FOUNDER))

        assert response.outcome == ControlPlaneEmailOutcome.OPTED_OUT
        send.assert_not_called()

    def test_it_waits_a_day_after_another_email(
        self, send: MagicMock, user: MagicMock
    ) -> None:
        claim(user.id, "trial_day1", NOW, DAY)

        response = send_control_plane_email(_request(FOUNDER))

        assert response.outcome == ControlPlaneEmailOutcome.TOO_SOON
        send.assert_not_called()

    def test_a_failed_send_is_released_for_a_retry(
        self, send: MagicMock, user: MagicMock
    ) -> None:
        send.side_effect = ConnectionError("smtp down")

        response = send_control_plane_email(_request(FOUNDER))

        assert response.outcome == ControlPlaneEmailOutcome.SEND_FAILED
        assert FOUNDER_FEEDBACK_KEY not in load_sent_record(user.id).sent

    @pytest.mark.usefixtures("send")
    def test_an_address_with_no_account_is_not_emailed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            control_plane_emails, "get_user_by_email", lambda _email, _db: None
        )

        response = send_control_plane_email(_request(FOUNDER))

        assert response.outcome == ControlPlaneEmailOutcome.NO_USER

    def test_a_deleted_workspace_is_not_opened(
        self, send: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            control_plane_emails, "tenant_schema_exists", lambda _: False
        )
        session = MagicMock()
        monkeypatch.setattr(control_plane_emails, "get_session_with_tenant", session)

        response = send_control_plane_email(_request(FOUNDER))

        assert response.outcome == ControlPlaneEmailOutcome.TENANT_NOT_FOUND
        session.assert_not_called()
        send.assert_not_called()

    @pytest.mark.usefixtures("send")
    def test_the_workspace_is_left_after_the_call(self) -> None:
        before = CURRENT_TENANT_ID_CONTEXTVAR.get()

        send_control_plane_email(_request(FOUNDER))

        assert CURRENT_TENANT_ID_CONTEXTVAR.get() == before

    @pytest.mark.usefixtures("workspace")
    def test_the_unsubscribe_link_names_the_workspace(
        self, monkeypatch: pytest.MonkeyPatch, user: MagicMock
    ) -> None:
        """Sent for real down to the transport: the link is signed for the
        workspace the control plane named."""
        monkeypatch.setattr(unsubscribe, "USER_AUTH_SECRET", "test-secret-" + "x" * 32)
        monkeypatch.setattr(unsubscribe, "WEB_DOMAIN", "https://cloud.example.com")
        monkeypatch.setattr(branding, "MULTI_TENANT", True)

        with patch.object(email_utils, "send_email") as transport:
            send_control_plane_email(_request(FOUNDER))

        link = transport.call_args.kwargs["unsubscribe_url"]
        token = link.split("token=", 1)[1]
        assert unsubscribe.read_token(token) == (TENANT, user.id)


@pytest.mark.parametrize(
    ("scope", "status"),
    [
        (access.CONTROL_PLANE_SCOPE_EMAIL_SEND, 200),
        (access.CONTROL_PLANE_SCOPE_TENANT_CREATE, 403),
    ],
    ids=["email-grant", "tenant-grant"],
)
def test_only_the_email_grant_can_send(
    monkeypatch: pytest.MonkeyPatch, scope: str, status: int
) -> None:
    secret, api_key = "data-plane-secret-" + "s" * 32, "api-key"
    monkeypatch.setattr(access, "DATA_PLANE_SECRET", secret)
    monkeypatch.setattr(access, "EXPECTED_API_KEY", api_key)
    app = FastAPI()
    register_onyx_exception_handlers(app)
    app.include_router(control_plane_api.router)
    token = jwt.encode(
        {"scope": scope, "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
        secret,
        algorithm=access.JWT_ALGORITHM,
    )

    with patch.object(license_notifications, "send_rendered_email") as send:
        response = TestClient(app).post(
            "/tenants/emails",
            json=LICENSE,
            headers={"Authorization": f"Bearer {token}", "X-API-KEY": api_key},
        )

    assert response.status_code == status
    assert send.called is (status == 200)
