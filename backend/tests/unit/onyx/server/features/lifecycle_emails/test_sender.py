"""A lifecycle email is sent rendered, with the Onyx wordmark when no
workspace can be read."""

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


def test_sends_the_rendered_email_with_signed_out_branding() -> None:
    with (
        patch.object(sender, "load_branding", return_value=onyx_branding()) as load,
        patch.object(sender, "send_rendered_email") as send,
    ):
        send_lifecycle_email("someone@example.com", EMAIL, {"name": "Ada"})

    load.assert_called_once_with(signed_out=True)
    recipient, rendered = send.call_args.args
    expected = EMAIL.render({"name": "Ada"}, onyx_branding(), "someone@example.com")
    assert recipient == "someone@example.com"
    assert rendered == expected
    assert "Sent to someone@example.com." in rendered.text
