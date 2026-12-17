"""A lifecycle email is sent rendered, with the branding's images."""

from unittest.mock import patch

from onyx.server.features.email_layout.blocks import Button, Paragraph
from onyx.server.features.email_layout.branding import onyx_branding
from onyx.server.features.lifecycle_emails import sender
from onyx.server.features.lifecycle_emails.models import EmailDefinition
from onyx.server.features.lifecycle_emails.sender import send_lifecycle_email

EMAIL = EmailDefinition(
    key="welcome",
    subject="Welcome, {name}",
    heading="Welcome",
    reason="Sent to {recipient}.",
    body=(Paragraph(text="Hello."), Button(label="Open", path="/app")),
)


def test_sends_the_rendered_email_with_the_branding() -> None:
    with (
        patch.object(sender, "load_branding", return_value=onyx_branding()),
        patch.object(sender, "send_email") as send_email,
    ):
        send_lifecycle_email("someone@example.com", EMAIL, {"name": "Ada"})

    recipient, subject, html, text = send_email.call_args.args
    rendered = EMAIL.render({"name": "Ada"}, onyx_branding(), "someone@example.com")
    assert recipient == "someone@example.com"
    assert (subject, html, text) == (rendered.subject, rendered.html, rendered.text)
    assert "Sent to someone@example.com." in text
    assert send_email.call_args.kwargs["inline_images"] == onyx_branding().images()
