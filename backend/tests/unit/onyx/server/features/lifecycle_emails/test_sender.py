"""A lifecycle email is sent rendered, with the email branding's name and logo."""

from unittest.mock import patch

from onyx.server.features.lifecycle_emails import sender
from onyx.server.features.lifecycle_emails.definitions import (
    Button,
    EmailDefinition,
    Paragraph,
)
from onyx.server.features.lifecycle_emails.sender import send_lifecycle_email

EMAIL = EmailDefinition(
    key="welcome",
    subject="Welcome, {name}",
    heading="Welcome",
    body=(Paragraph(text="Hello."), Button(label="Open", path="/app")),
)


def test_sends_the_rendered_email_with_the_branding() -> None:
    with (
        patch.object(sender, "load_email_branding", return_value=("Acme", b"png")),
        patch.object(sender, "send_email") as send_email,
    ):
        send_lifecycle_email("someone@example.com", EMAIL, {"name": "Ada"})

    recipient, subject, html, text = send_email.call_args.args
    rendered = EMAIL.render({"name": "Ada"}, "Acme")
    assert recipient == "someone@example.com"
    assert (subject, html, text) == (rendered.subject, rendered.html, rendered.text)
    assert 'alt="Acme Logo"' in html
    assert send_email.call_args.kwargs["inline_png"] == ("logo.png", b"png")
