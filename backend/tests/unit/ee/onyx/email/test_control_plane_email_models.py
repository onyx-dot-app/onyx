"""The requests the control plane may send, told apart by ``key``."""

from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from ee.onyx.email.control_plane.models import (
    EmailRequest,
    FounderFeedbackRequest,
    LicenseDeliveryRequest,
    LicenseExpiryRequest,
)

TENANT = "tenant_00000000-0000-0000-0000-000000000001"
FOUNDER = {"key": "founder_feedback", "recipient": "ada@acme.com", "tenant_id": TENANT}
EXPIRY = {
    "key": "license_expiry",
    "recipient": "ada@acme.com",
    "stage": "t_30d",
    "expires_at": "2027-01-20T00:00:00Z",
}
DELIVERY = {
    "key": "license_delivery",
    "recipient": "ada@acme.com",
    "cc": "sam@acme.com",
    "license_data": "c2VjcmV0LWxpY2Vuc2U=",
}
REQUESTS: TypeAdapter[EmailRequest] = TypeAdapter(EmailRequest)


@pytest.mark.parametrize(
    ("body", "model"),
    [
        (FOUNDER, FounderFeedbackRequest),
        (EXPIRY, LicenseExpiryRequest),
        (DELIVERY, LicenseDeliveryRequest),
        ({**DELIVERY, "cc": None}, LicenseDeliveryRequest),
    ],
)
def test_each_key_reads_as_its_own_request(body: dict[str, Any], model: type) -> None:
    assert isinstance(REQUESTS.validate_python(body), model)


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({**FOUNDER, "key": "welcome"}, id="unknown-key"),
        pytest.param(
            {"key": "founder_feedback", "tenant_id": TENANT}, id="no-recipient"
        ),
        pytest.param({**FOUNDER, "recipient": "not-an-address"}, id="bad-address"),
        pytest.param({**FOUNDER, "tenant_id": "public"}, id="not-a-workspace"),
        pytest.param(
            {**FOUNDER, "calendar_link": "https://evil.example.com"},
            id="link-from-the-caller",
        ),
        pytest.param({**EXPIRY, "stage": "none"}, id="no-warning-stage"),
        pytest.param({**EXPIRY, "expires_at": "soon"}, id="bad-date"),
        pytest.param({**DELIVERY, "license_data": ""}, id="empty-license"),
        pytest.param({**DELIVERY, "license_data": "x" * 16385}, id="license-too-long"),
        pytest.param({**DELIVERY, "cc": "not-an-address"}, id="bad-cc"),
        pytest.param({**DELIVERY, "tenant_id": TENANT}, id="extra-field"),
    ],
)
def test_a_malformed_request_is_refused(body: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        REQUESTS.validate_python(body)


def test_a_refused_license_request_does_not_repeat_the_license() -> None:
    """A missing field's message would otherwise print the whole request."""
    body = {name: value for name, value in DELIVERY.items() if name != "recipient"}
    with pytest.raises(ValidationError) as refused:
        LicenseDeliveryRequest.model_validate(body)

    assert DELIVERY["license_data"] not in str(refused.value)
