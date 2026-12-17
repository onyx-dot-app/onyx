"""Sends lifecycle emails through the configured email sender."""

from collections.abc import Mapping

from onyx.auth.email_utils import send_rendered_email
from onyx.server.features.email_layout.branding import load_branding
from onyx.server.features.lifecycle_emails.models import EmailDefinition


def send_lifecycle_email(
    user_email: str,
    email: EmailDefinition,
    fields: Mapping[str, str] | None = None,
) -> None:
    """Renders ``email`` and sends it. Raises when no sender is configured or
    the send fails. The person may have no workspace yet."""
    rendered = email.render(fields or {}, load_branding(signed_out=True), user_email)
    send_rendered_email(user_email, rendered)
