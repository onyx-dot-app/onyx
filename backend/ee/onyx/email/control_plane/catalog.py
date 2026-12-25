"""What each control-plane email says."""

from ee.onyx.email.license import LICENSE_EXPIRY_EMAIL
from ee.onyx.server.license.models import LicensePayload
from onyx.email.definition import EmailDefinition
from onyx.email.layout.blocks import Button, Facts, Note, Paragraph, literal

LICENSE_FILE_NAME = "onyx-license.lic"

LICENSE_EXPIRY_REGISTRANT = LICENSE_EXPIRY_EMAIL.model_copy(
    update={
        "reason": "Sent to {recipient} because this address registered an Onyx license."
    }
)


def founder_feedback_email(calendar_link: str) -> EmailDefinition:
    """The founder's request for a short call about the person's first days
    with Onyx."""
    return EmailDefinition(
        key="founder_feedback",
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


def license_delivery_email(payload: LicensePayload) -> EmailDefinition:
    """The new license's facts, read from the signed payload, and how to use
    the attached file."""
    organization = (
        (("Organization", payload.organization_name),)
        if payload.organization_name
        else ()
    )
    return EmailDefinition(
        key="license_delivery",
        subject="Your Onyx Enterprise license",
        preheader="Your license file is attached.",
        heading="Your Onyx Enterprise license is ready",
        body=(
            Facts(
                rows=(
                    *organization,
                    ("Seats", str(payload.seats)),
                    ("Billing period ends", payload.expires_at.strftime("%Y-%m-%d")),
                )
            ),
            Paragraph(
                text="This license covers your current billing period. You'll "
                "receive a new license automatically when your subscription renews."
            ),
            Paragraph(
                text="Your license file is attached. Keep this email: you can use "
                "the file to activate your deployment again if needed."
            ),
            Paragraph(
                text="To activate it:\n"
                "1. In Onyx, open Admin Panel → Plans & Billing\n"
                "2. At the bottom of the page, click Activate License Key, or Update "
                "License Key if a license is already active\n"
                "3. Attach the license file and click Activate License, or Update "
                "License"
            ),
            Note(
                text="If your deployment can reach the internet, the license may "
                "already be applied. You can check this in your admin panel."
            ),
        ),
        reason="Sent to {recipient} because an Onyx Enterprise license was issued.",
    )
