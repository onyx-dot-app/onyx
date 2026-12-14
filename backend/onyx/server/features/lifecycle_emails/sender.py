"""Sends lifecycle emails through the configured email sender."""

from collections.abc import Mapping

from onyx.auth.email_utils import load_email_branding, send_email
from onyx.server.features.lifecycle_emails.definitions import EmailDefinition


def send_lifecycle_email(
    user_email: str,
    email: EmailDefinition,
    fields: Mapping[str, str] | None = None,
) -> None:
    """Renders ``email`` and sends it. Raises when no sender is configured or
    the send fails."""
    application_name, logo = load_email_branding()
    rendered = email.render(fields, application_name)
    send_email(
        user_email,
        rendered.subject,
        rendered.html,
        rendered.text,
        inline_png=("logo.png", logo),
    )
