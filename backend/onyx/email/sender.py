"""The only way to send an ``EmailDefinition``: a required email, which the
person cannot stop, or an optional one, which carries an unsubscribe link and
is not sent after the person unsubscribed."""

from collections.abc import Mapping, Sequence
from uuid import UUID

from onyx.email.definition import EmailDefinition
from onyx.email.layout.branding import load_branding
from onyx.email.layout.models import Branding
from onyx.email.models import EmailAttachment, EmailOutcome
from onyx.email.opt_out import load_opt_out
from onyx.email.transport import send_rendered_email
from onyx.email.unsubscribe import unsubscribe_url


def send_required_email(
    recipient: str,
    email: EmailDefinition,
    fields: Mapping[str, str],
    *,
    branding: Branding | None = None,
    cc: Sequence[str] = (),
    attachments: Sequence[EmailAttachment] = (),
    archive: bool = True,
) -> None:
    """Sends an email the person cannot stop, such as an account, license or
    sign-up email. ``branding`` defaults to the signed-out branding. Raises
    when the send fails."""
    if email.optional:
        raise ValueError(f"Bug: {email.key} is optional, use send_optional_email")
    rendered = email.render(
        fields, branding or load_branding(signed_out=True), recipient
    )
    send_rendered_email(
        recipient, rendered, archive=archive, cc=cc, attachments=attachments
    )


def send_optional_email(
    user_id: UUID, recipient: str, email: EmailDefinition, fields: Mapping[str, str]
) -> EmailOutcome:
    """Sends an email the person can unsubscribe from, such as a trial nudge,
    with their unsubscribe link, unless they unsubscribed. Raises when the
    send fails."""
    if not email.optional:
        raise ValueError(f"Bug: {email.key} is required, use send_required_email")
    # A cached read could miss an opt-out made a moment ago on another server.
    if load_opt_out(user_id, refresh_cache=True) is not None:
        return EmailOutcome.OPTED_OUT
    rendered = email.render(
        fields, load_branding(signed_out=True), recipient, unsubscribe_url(user_id)
    )
    send_rendered_email(recipient, rendered)
    return EmailOutcome.SENT
