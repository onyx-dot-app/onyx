"""A lifecycle email renders through the email layout with its own subject,
preheader, heading, blocks and footer reason."""

from onyx.server.features.email_layout.blocks import Button, Paragraph
from onyx.server.features.email_layout.branding import onyx_branding
from onyx.server.features.lifecycle_emails.models import EmailDefinition

EMAIL = EmailDefinition(
    key="test",
    subject="Hello {name}",
    preheader="About {name}",
    heading="Hi {name}",
    reason="Sent to {recipient}.",
    body=(Paragraph(text="First."), Button(label="Open", path="/app")),
)


def test_render_fills_the_fields_and_the_reason() -> None:
    rendered = EMAIL.render({"name": "Ada"}, onyx_branding(), "ada@example.com")

    assert rendered.subject == "Hello Ada"
    assert rendered.text.startswith("Hi Ada\n\nFirst.\n\nOpen: ")
    assert "\n\nSent to ada@example.com." in rendered.text
    assert "About Ada" in rendered.html
    assert ">Sent to ada@example.com.</p>" in rendered.html
