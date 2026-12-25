"""The license expiry copy, shared by the in-app banner and the emails, and the
license expiry email."""

from datetime import datetime

from ee.onyx.utils.license_expiry import ExpiryWarningStage
from onyx.email.definition import EmailDefinition
from onyx.email.layout.blocks import Paragraph
from onyx.email.layout.branding import onyx_branding
from onyx.email.sender import send_required_email

LICENSE_EXPIRY_EMAIL = EmailDefinition(
    key="license_expiry",
    subject="{subject}",
    heading="{heading}",
    body=(Paragraph(text="{message}"),),
    reason="Sent to {recipient} because you are an admin of this Onyx deployment.",
)


def send_license_expiry_email(
    recipient: str, email: EmailDefinition, *, heading: str, message: str, subject: str
) -> None:
    """Sends ``email`` with the copy from ``build_license_copy``. The license is
    Onyx's, so the email carries the Onyx wordmark. Raises when the send
    fails."""
    send_required_email(
        recipient,
        email,
        {"subject": subject, "heading": heading, "message": message},
        branding=onyx_branding(),
    )


def _build_trial_copy(
    stage: ExpiryWarningStage, expires_str: str, grace_days_remaining: int
) -> tuple[str, str, str]:
    """Trial-end wording for the same stages, since a trial reaching its end
    is a subscription starting rather than access being lost."""
    if stage == ExpiryWarningStage.GRACE:
        return (
            f"Onyx trial ended. {grace_days_remaining} grace days remaining",
            f"Your trial ended on {expires_str} and billing has not started. "
            f"You have {grace_days_remaining} day(s) of access remaining. Check "
            "your payment method in Plans & Billing to keep Onyx running.",
            f"Onyx trial ended. {grace_days_remaining} grace days remaining",
        )
    when = (
        "within 24 hours" if stage == ExpiryWarningStage.T_1D else f"on {expires_str}"
    )
    return (
        f"Onyx trial ends {expires_str}",
        f"Your trial ends {when} and billing begins then. Visit Plans & "
        "Billing to change your plan or cancel.",
        f"Your Onyx trial ends {expires_str}",
    )


def build_license_copy(
    stage: ExpiryWarningStage,
    expires_at: datetime,
    grace_days_remaining: int,
    renewal_error: str | None = None,
    is_trial: bool = False,
) -> tuple[str, str, str]:
    """Returns (banner_title, banner_description, email_subject)."""
    if stage == ExpiryWarningStage.NONE:
        raise ValueError(f"Unsupported stage for notification copy: {stage}")
    expires_str = expires_at.strftime("%Y-%m-%d")
    if renewal_error and is_trial:
        return (
            "Onyx could not start your subscription",
            f"Your trial ended on {expires_str} and billing could not start: "
            f"{renewal_error} You have {grace_days_remaining} day(s) of grace "
            "access remaining.",
            "Action required: Onyx could not start your subscription",
        )
    if renewal_error:
        return (
            "Onyx could not renew your license",
            f"Your license expired on {expires_str} and the automatic renewal "
            f"failed: {renewal_error} You have {grace_days_remaining} day(s) of "
            "grace access remaining.",
            "Action required: Onyx license renewal failed",
        )
    if is_trial:
        return _build_trial_copy(stage, expires_str, grace_days_remaining)
    if stage == ExpiryWarningStage.T_30D:
        return (
            f"Onyx license expires {expires_str}",
            "Your license will expire in approximately 30 days. Contact your "
            "Onyx representative to renew.",
            "Action required: Onyx license expires in ~30 days",
        )
    if stage == ExpiryWarningStage.T_14D:
        return (
            f"Onyx license expires {expires_str}",
            "Your license will expire in approximately 2 weeks. Renewal must "
            "be completed soon to avoid service interruption.",
            "Action required: Onyx license expires in ~2 weeks",
        )
    if stage == ExpiryWarningStage.T_1D:
        return (
            f"Onyx license expires tomorrow ({expires_str})",
            "Your license expires within 24 hours. Renew immediately to avoid "
            "service interruption.",
            "URGENT: Onyx license expires within 24 hours",
        )
    if stage == ExpiryWarningStage.GRACE:
        return (
            f"Onyx license expired. {grace_days_remaining} grace days remaining",
            f"Your license expired on {expires_str}. You have "
            f"{grace_days_remaining} day(s) of grace access remaining before "
            "the instance is gated. Renew now.",
            f"Onyx license expired. {grace_days_remaining} grace days remaining",
        )
    raise ValueError(f"Unsupported stage for notification copy: {stage}")
