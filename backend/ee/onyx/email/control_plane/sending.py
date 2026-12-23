"""Sends the email the control plane asked for. The control plane keeps the
record of what it asked; nothing here is stored. Each failure is an HTTP error,
so the reply carries only a normal outcome."""

from ee.onyx.email.control_plane.catalog import (
    LICENSE_EXPIRY_REGISTRANT,
    LICENSE_FILE_NAME,
    founder_feedback_email,
    license_delivery_email,
)
from ee.onyx.email.control_plane.models import (
    ControlPlaneEmailResponse,
    EmailRequest,
    FounderFeedbackRequest,
    LicenseDeliveryRequest,
    LicenseExpiryRequest,
)
from ee.onyx.email.license import build_license_copy, send_license_expiry_email
from ee.onyx.utils.license import format_license_file, verify_license_signature
from ee.onyx.utils.license_expiry import get_grace_days_remaining
from onyx.configs.app_configs import EMAIL_CONFIGURED, FOUNDER_CALENDAR_LINK
from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.engine.tenant_utils import tenant_schema_exists
from onyx.db.users import get_user_by_email
from onyx.email.layout.branding import onyx_branding
from onyx.email.models import EmailAttachment, EmailOutcome
from onyx.email.sender import send_optional_email, send_required_email
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

logger = setup_logger()


def _founder_feedback(request: FounderFeedbackRequest) -> EmailOutcome:
    if not FOUNDER_CALENDAR_LINK:
        raise OnyxError(
            OnyxErrorCode.SERVICE_UNAVAILABLE, "The founder calendar link is not set"
        )
    if not tenant_schema_exists(request.tenant_id):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "No workspace with this id")
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(request.tenant_id)
    try:
        # The session closes before the send, so no connection waits on mail.
        with get_session_with_tenant(tenant_id=request.tenant_id) as db_session:
            user = get_user_by_email(request.recipient, db_session)
            if user is None:
                raise OnyxError(
                    OnyxErrorCode.USER_NOT_FOUND,
                    "No user with this address in the workspace",
                )
            user_id, address = user.id, user.email
            email = founder_feedback_email(FOUNDER_CALENDAR_LINK).resolve(
                db_session, user
            )
        return send_optional_email(user_id, address, email, {})
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


def _license_expiry(request: LicenseExpiryRequest) -> EmailOutcome:
    heading, message, subject = build_license_copy(
        request.stage, request.expires_at, get_grace_days_remaining(request.expires_at)
    )
    send_license_expiry_email(
        request.recipient,
        LICENSE_EXPIRY_REGISTRANT,
        heading=heading,
        message=message,
        subject=subject,
    )
    return EmailOutcome.SENT


def _license_delivery(request: LicenseDeliveryRequest) -> EmailOutcome:
    try:
        payload = verify_license_signature(request.license_data)
    except ValueError:
        # verify_license_signature logged why; the blob is never logged.
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "The license does not verify")
    send_required_email(
        request.recipient,
        license_delivery_email(payload),
        {},
        branding=onyx_branding(),
        cc=(request.cc,) if request.cc else (),
        attachments=(
            EmailAttachment(
                filename=LICENSE_FILE_NAME,
                content=format_license_file(request.license_data).encode(),
            ),
        ),
        # The license is a credential, so it gets no archive copy.
        archive=False,
    )
    return EmailOutcome.SENT


def _handle(request: EmailRequest) -> EmailOutcome:
    match request:
        case FounderFeedbackRequest():
            return _founder_feedback(request)
        case LicenseExpiryRequest():
            return _license_expiry(request)
        case LicenseDeliveryRequest():
            return _license_delivery(request)


def send(request: EmailRequest) -> ControlPlaneEmailResponse:
    """Sends the email. Raises ``OnyxError``: 503 when email or the founder
    link is not set up, 404 for an unknown workspace or address, 400 for a
    license that does not verify, and 502 when the send fails."""
    if not EMAIL_CONFIGURED:
        raise OnyxError(OnyxErrorCode.SERVICE_UNAVAILABLE, "Email is not configured")
    try:
        outcome = _handle(request)
    except OnyxError:
        raise
    except Exception:
        logger.exception(
            "The %s email to %s did not go", request.key, request.recipient
        )
        raise OnyxError(OnyxErrorCode.BAD_GATEWAY, "The email could not be sent")
    return ControlPlaneEmailResponse(outcome=outcome)
