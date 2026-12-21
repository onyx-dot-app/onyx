"""Emails the control plane asks the data plane to send. The control plane
names the email and gives the facts; the data plane writes, lays out and sends
it, and keeps the record of what a person was sent."""

from datetime import datetime, timezone

from ee.onyx.server.tenants.models import (
    ControlPlaneEmailOutcome,
    ControlPlaneEmailRequest,
    ControlPlaneEmailResponse,
    LicenseExpiryEmailRequest,
)
from ee.onyx.utils.license_expiry import get_grace_days_remaining
from ee.onyx.utils.license_notifications import (
    LICENSE_EXPIRY_REGISTRANT_EMAIL,
    build_license_copy,
    send_license_expiry_email,
)
from onyx.configs.app_configs import EMAIL_CONFIGURED
from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.engine.tenant_utils import tenant_schema_exists
from onyx.db.users import get_user_by_email
from onyx.server.features.email_layout.blocks import Button, Paragraph, literal
from onyx.server.features.lifecycle_emails.engine import send_once
from onyx.server.features.lifecycle_emails.models import ClaimResult, EmailDefinition
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

logger = setup_logger()

# Stored in the person's record of sent emails, so it must not change.
FOUNDER_FEEDBACK_KEY = "founder_feedback"

_OUTCOME_OF_CLAIM = {
    ClaimResult.CLAIMED: ControlPlaneEmailOutcome.SENT,
    ClaimResult.SENT_ALREADY: ControlPlaneEmailOutcome.ALREADY_SENT,
    ClaimResult.OPTED_OUT: ControlPlaneEmailOutcome.OPTED_OUT,
    ClaimResult.TOO_SOON: ControlPlaneEmailOutcome.TOO_SOON,
}


def founder_feedback_email(calendar_link: str) -> EmailDefinition:
    """The founder's request for a short call about the person's first days
    with Onyx."""
    return EmailDefinition(
        key=FOUNDER_FEEDBACK_KEY,
        subject="Quick feedback request from Onyx's founder",
        preheader="Would you have 15 minutes to share how Onyx is working for you?",
        heading="Hey,",
        body=(
            Paragraph(
                text="Founder of Onyx here. Thank you for trying our platform. "
                "I hope you're finding it valuable."
            ),
            Paragraph(
                text="Would you or someone on your team have 15 minutes to share "
                "your experience so far? We're always working to improve, and "
                "your feedback would be extremely helpful."
            ),
            Button(label="Pick a time", path=literal(calendar_link)),
            Paragraph(text="Thanks again,\nChris"),
        ),
        reason="Sent to {recipient} because an Onyx workspace was created with "
        "this address.",
        optional=True,
    )


def _send_license_expiry(
    request: LicenseExpiryEmailRequest,
) -> ControlPlaneEmailOutcome:
    copy = build_license_copy(
        request.stage, request.expires_at, get_grace_days_remaining(request.expires_at)
    )
    try:
        send_license_expiry_email(
            LICENSE_EXPIRY_REGISTRANT_EMAIL, request.recipient, *copy
        )
    except Exception:
        logger.exception("Failed to send the license expiry email")
        return ControlPlaneEmailOutcome.SEND_FAILED
    return ControlPlaneEmailOutcome.SENT


def _send_to_user(
    tenant_id: str, recipient: str, email: EmailDefinition
) -> ControlPlaneEmailOutcome:
    with get_session_with_tenant(tenant_id=tenant_id) as db_session:
        user = get_user_by_email(recipient, db_session)
    if user is None:
        return ControlPlaneEmailOutcome.NO_USER
    try:
        result = send_once(user.id, user.email, email, {}, datetime.now(timezone.utc))
    except Exception:
        logger.exception("Failed to send email %s in %s", email.key, tenant_id)
        return ControlPlaneEmailOutcome.SEND_FAILED
    return _OUTCOME_OF_CLAIM[result]


def _send_workspace_email(
    tenant_id: str, recipient: str, email: EmailDefinition
) -> ControlPlaneEmailOutcome:
    """Sends ``email`` once to the workspace's user with this address."""
    if not tenant_schema_exists(tenant_id):
        return ControlPlaneEmailOutcome.TENANT_NOT_FOUND
    tenant = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
    try:
        return _send_to_user(tenant_id, recipient, email)
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(tenant)


def _send(request: ControlPlaneEmailRequest) -> ControlPlaneEmailOutcome:
    if not EMAIL_CONFIGURED:
        logger.warning("Email is not configured, so the control plane's email waits")
        return ControlPlaneEmailOutcome.NOT_CONFIGURED
    if isinstance(request, LicenseExpiryEmailRequest):
        return _send_license_expiry(request)
    return _send_workspace_email(
        request.tenant_id,
        request.recipient,
        founder_feedback_email(request.calendar_link),
    )


def send_control_plane_email(
    request: ControlPlaneEmailRequest,
) -> ControlPlaneEmailResponse:
    """Sends the email the control plane asked for, at most once per person
    for a workspace email, and says whether asking again can help."""
    return ControlPlaneEmailResponse(outcome=_send(request))
