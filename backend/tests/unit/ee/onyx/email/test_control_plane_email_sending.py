"""Each control-plane email: what it sends, and the HTTP error for each way it
cannot."""

import base64
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import TypeAdapter

from ee.onyx.email.control_plane import sending
from ee.onyx.email.control_plane.models import EmailRequest
from ee.onyx.email.license import build_license_copy
from ee.onyx.server.license.models import LicensePayload, PlanType
from ee.onyx.utils.license import normalize_license_file, verify_license_signature
from ee.onyx.utils.license_expiry import ExpiryWarningStage, get_grace_days_remaining
from onyx.email import sender, unsubscribe
from onyx.email.layout import branding
from onyx.email.layout.models import RenderedEmail
from onyx.email.models import EmailAttachment, EmailOutcome
from onyx.email.opt_out import opt_out
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR
from tests.unit.ee.onyx.utils.license_signing import (
    create_signed_license,
    generate_test_key_pair,
)
from tests.unit.fakes import fake_sent_records

TENANT = "tenant_00000000-0000-0000-0000-000000000001"
LINK = "https://cal.example.com/chris?{week}"
REQUESTS: TypeAdapter[EmailRequest] = TypeAdapter(EmailRequest)
KEYS = generate_test_key_pair()


def _request(**body: Any) -> EmailRequest:
    return REQUESTS.validate_python(body)


def _founder(**change: Any) -> EmailRequest:
    body = {"key": "founder_feedback", "recipient": "ada@acme.com", "tenant_id": TENANT}
    return _request(**{**body, **change})


def _expiry(stage: str = "t_30d") -> EmailRequest:
    return _request(
        key="license_expiry",
        recipient="owner@example.org",
        stage=stage,
        expires_at="2027-01-20T00:00:00Z",
    )


def _payload(**change: Any) -> LicensePayload:
    fields: dict[str, Any] = {
        "version": "1.0",
        "tenant_id": "tenant_self_hosted",
        "organization_name": "Acme <Corp>",
        "issued_at": datetime(2026, 12, 1, tzinfo=timezone.utc),
        "expires_at": datetime(2027, 1, 1, tzinfo=timezone.utc),
        "seats": 25,
        "plan_type": PlanType.MONTHLY,
    }
    return LicensePayload(**{**fields, **change})


def _delivery(license_data: str, cc: str | None = "creator@acme.com") -> EmailRequest:
    return _request(
        key="license_delivery",
        recipient="billing@acme.com",
        cc=cc,
        license_data=license_data,
    )


@pytest.fixture(autouse=True)
def email_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sending, "EMAIL_CONFIGURED", True)
    monkeypatch.setattr(sending, "FOUNDER_CALENDAR_LINK", LINK)


@pytest.fixture
def send(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Every rendered email the senders hand to the transport."""
    send = MagicMock()
    monkeypatch.setattr(sender, "send_rendered_email", send)
    return send


@pytest.fixture
def trusted(monkeypatch: pytest.MonkeyPatch) -> rsa.RSAPrivateKey:
    """The test key signs licenses that the data plane trusts."""
    private_key, public_key = KEYS
    monkeypatch.setattr("ee.onyx.utils.license._get_public_keys", lambda: [public_key])
    return private_key


def _rendered(send: MagicMock) -> RenderedEmail:
    return send.call_args.args[1]


class TestFounderFeedback:
    @pytest.fixture
    def user(self, monkeypatch: pytest.MonkeyPatch) -> MagicMock:
        """One workspace with one person, ada@acme.com, and opt-outs in memory."""
        person = MagicMock(id=uuid4(), email="ada@acme.com")
        tenants: list[tuple[str, str | None]] = []

        @contextmanager
        def session(tenant_id: str) -> Iterator[MagicMock]:
            tenants.append((tenant_id, CURRENT_TENANT_ID_CONTEXTVAR.get()))
            yield MagicMock()

        fake_sent_records(monkeypatch)
        # A Cloud workspace, which always gets the Onyx wordmark.
        monkeypatch.setattr(branding, "MULTI_TENANT", True)
        monkeypatch.setattr(unsubscribe, "USER_AUTH_SECRET", "s" * 32)
        monkeypatch.setattr(sending, "tenant_schema_exists", lambda t: t == TENANT)
        monkeypatch.setattr(sending, "get_session_with_tenant", session)
        monkeypatch.setattr(
            sending,
            "get_user_by_email",
            lambda address, _db: person if address == person.email else None,
        )
        person.tenants_seen = tenants
        return person

    def test_goes_with_the_calendar_link_and_the_workspace_unsubscribe_link(
        self, send: MagicMock, user: MagicMock
    ) -> None:
        reply = sending.send(_founder())

        assert reply.outcome is EmailOutcome.SENT
        rendered = _rendered(send)
        assert f'href="{LINK}"' in rendered.html.replace("&amp;", "&")
        assert rendered.unsubscribe_url is not None
        token = rendered.unsubscribe_url.split("token=", 1)[1]
        assert unsubscribe.read_token(token) == (TENANT, user.id)
        assert user.tenants_seen == [(TENANT, TENANT)]
        assert CURRENT_TENANT_ID_CONTEXTVAR.get() != TENANT

    @pytest.mark.usefixtures("user")
    def test_goes_again_when_asked_again(self, send: MagicMock) -> None:
        """Whether it went is the control plane's record, not the data plane's."""
        sending.send(_founder())
        sending.send(_founder())

        assert send.call_count == 2

    def test_an_opt_out_stops_it(self, send: MagicMock, user: MagicMock) -> None:
        opt_out(user.id, datetime.now(timezone.utc))

        assert sending.send(_founder()).outcome is EmailOutcome.OPTED_OUT
        send.assert_not_called()

    @pytest.mark.parametrize(
        ("change", "code"),
        [
            ({"tenant_id": "tenant_00000000-0000-0000-0000-000000000002"}, "NOT_FOUND"),
            ({"recipient": "left@acme.com"}, "USER_NOT_FOUND"),
        ],
    )
    @pytest.mark.usefixtures("user")
    def test_an_unknown_workspace_or_person_is_not_found(
        self, send: MagicMock, change: dict[str, str], code: str
    ) -> None:
        with pytest.raises(OnyxError) as refused:
            sending.send(_founder(**change))

        assert refused.value.error_code is OnyxErrorCode[code]
        send.assert_not_called()

    @pytest.mark.usefixtures("user")
    def test_the_workspace_is_left_after_a_failed_send(self, send: MagicMock) -> None:
        send.side_effect = ConnectionError("smtp down")

        with pytest.raises(OnyxError):
            sending.send(_founder())

        assert CURRENT_TENANT_ID_CONTEXTVAR.get() != TENANT

    @pytest.mark.usefixtures("user")
    def test_waits_while_the_calendar_link_is_not_set(
        self, monkeypatch: pytest.MonkeyPatch, send: MagicMock
    ) -> None:
        monkeypatch.setattr(sending, "FOUNDER_CALENDAR_LINK", "")

        with pytest.raises(OnyxError) as refused:
            sending.send(_founder())

        assert refused.value.error_code is OnyxErrorCode.SERVICE_UNAVAILABLE
        send.assert_not_called()


class TestLicenseExpiry:
    @pytest.mark.parametrize("stage", ["t_30d", "t_14d", "t_1d", "grace"])
    def test_each_stage_sends_the_admins_copy_with_the_registrants_reason(
        self, send: MagicMock, stage: str
    ) -> None:
        expires_at = datetime(2027, 1, 20, tzinfo=timezone.utc)
        heading, message, subject = build_license_copy(
            ExpiryWarningStage(stage), expires_at, get_grace_days_remaining(expires_at)
        )

        assert sending.send(_expiry(stage)).outcome is EmailOutcome.SENT

        recipient, rendered = send.call_args.args
        assert recipient == "owner@example.org"
        assert (rendered.subject, heading in rendered.text) == (subject, True)
        assert message in rendered.text
        assert "this address registered an Onyx license" in rendered.text
        assert 'alt="Onyx"' in rendered.html
        assert send.call_args.kwargs["archive"] is True


class TestLicenseDelivery:
    def test_attaches_the_verified_license_with_a_copy_to_the_registrant(
        self, send: MagicMock, trusted: rsa.RSAPrivateKey
    ) -> None:
        license_data = create_signed_license(trusted, _payload())

        assert sending.send(_delivery(license_data)).outcome is EmailOutcome.SENT

        recipient, rendered = send.call_args.args
        assert recipient == "billing@acme.com"
        kwargs = send.call_args.kwargs
        assert kwargs["cc"] == ("creator@acme.com",)
        assert kwargs["archive"] is False
        (file,) = kwargs["attachments"]
        assert isinstance(file, EmailAttachment)
        assert file.filename == "onyx-license.lic"
        assert file.content_type == "application/octet-stream"
        assert normalize_license_file(file.content.decode()) == license_data
        assert verify_license_signature(normalize_license_file(file.content.decode()))

    def test_shows_the_facts_from_the_signed_payload(
        self, send: MagicMock, trusted: rsa.RSAPrivateKey
    ) -> None:
        sending.send(_delivery(create_signed_license(trusted, _payload())))

        rendered = _rendered(send)
        assert "Organization: Acme <Corp>" in rendered.text
        assert "Acme &lt;Corp&gt;" in rendered.html
        assert "Seats: 25" in rendered.text
        assert "Billing period ends: 2027-01-01" in rendered.text
        assert rendered.unsubscribe_url is None

    def test_has_no_organization_row_without_a_name(
        self, send: MagicMock, trusted: rsa.RSAPrivateKey
    ) -> None:
        payload = _payload(organization_name=None)

        sending.send(_delivery(create_signed_license(trusted, payload), cc=None))

        assert "Organization" not in _rendered(send).text
        assert send.call_args.kwargs["cc"] == ()

    def test_a_tampered_license_is_refused(
        self, send: MagicMock, trusted: rsa.RSAPrivateKey
    ) -> None:
        signed = json.loads(
            base64.b64decode(create_signed_license(trusted, _payload()))
        )
        signed["payload"]["seats"] = 500
        tampered = base64.b64encode(json.dumps(signed).encode()).decode()

        for license_data in (tampered, "bm90LWpzb24=", "!!!"):
            with pytest.raises(OnyxError) as refused:
                sending.send(_delivery(license_data))
            assert refused.value.error_code is OnyxErrorCode.INVALID_INPUT
        send.assert_not_called()

    def test_a_license_from_another_key_is_refused(
        self,
        send: MagicMock,
        trusted: rsa.RSAPrivateKey,  # noqa: ARG002
    ) -> None:
        other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

        with pytest.raises(OnyxError) as refused:
            sending.send(_delivery(create_signed_license(other_key, _payload())))

        assert refused.value.error_code is OnyxErrorCode.INVALID_INPUT
        send.assert_not_called()


@pytest.mark.parametrize("request_body", ["expiry", "founder"])
def test_nothing_goes_while_email_is_not_configured(
    monkeypatch: pytest.MonkeyPatch, send: MagicMock, request_body: str
) -> None:
    monkeypatch.setattr(sending, "EMAIL_CONFIGURED", False)

    with pytest.raises(OnyxError) as refused:
        sending.send(_expiry() if request_body == "expiry" else _founder())

    assert refused.value.error_code is OnyxErrorCode.SERVICE_UNAVAILABLE
    send.assert_not_called()


def test_a_failed_send_is_a_bad_gateway(send: MagicMock) -> None:
    send.side_effect = ConnectionError("smtp down")

    with patch.object(sending.logger, "exception") as logged:
        with pytest.raises(OnyxError) as refused:
            sending.send(_expiry())

    assert refused.value.error_code is OnyxErrorCode.BAD_GATEWAY
    logged.assert_called_once()


def test_the_licence_copy_stays_valid_a_year_on() -> None:
    """The expiry stage copy needs no workspace, so it works for any date."""
    later = datetime.now(timezone.utc) + timedelta(days=365)
    assert build_license_copy(ExpiryWarningStage.GRACE, later, 3)[0]
