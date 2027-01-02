"""Sends lifecycle emails through the configured email sender."""

from collections.abc import Mapping
from uuid import UUID

from onyx.auth.email_utils import send_rendered_email
from onyx.server.features.email_layout.branding import load_branding
from onyx.server.features.lifecycle_emails.models import EmailDefinition
from onyx.server.features.lifecycle_emails.unsubscribe import unsubscribe_url


def send_lifecycle_email(
    user_email: str,
    email: EmailDefinition,
    fields: Mapping[str, str] | None = None,
    user_id: UUID | None = None,
) -> None:
    """Renders ``email`` and sends it. An optional email needs ``user_id`` for
    its unsubscribe link. Raises when no sender is configured or the send
    fails. The person may have no workspace yet."""
    if email.optional and user_id is None:
        raise ValueError(f"Optional email {email.key} needs the user it goes to")
    link = unsubscribe_url(user_id) if email.optional and user_id else None
    rendered = email.render(
        fields or {}, load_branding(signed_out=True), user_email, link
    )
    send_rendered_email(user_email, rendered)
