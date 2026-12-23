"""An email definition goes out through one of two senders: a required one,
with the signed-out branding unless told otherwise, or an optional one, with
the person's unsubscribe link and never after an opt-out."""

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from onyx.email import sender
from onyx.email.definition import EmailDefinition
from onyx.email.layout.blocks import Button, Paragraph
from onyx.email.layout.branding import onyx_branding
from onyx.email.models import EmailAttachment, EmailOutcome
from onyx.email.opt_out import opt_out
from onyx.email.sender import send_optional_email, send_required_email

EMAIL = EmailDefinition(
    key="welcome",
    subject="Welcome, {name}",
    heading="Welcome",
    reason="Sent to {recipient}.",
    body=(Paragraph(text="Hello."), Button(label="Open", path="/app")),
)
OPTIONAL = EMAIL.model_copy(update={"key": "nudge", "optional": True})


@pytest.fixture
def send(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    send = MagicMock()
    monkeypatch.setattr(sender, "send_rendered_email", send)
    return send


class TestRequired:
    def test_sends_the_rendered_email_with_signed_out_branding(
        self, send: MagicMock
    ) -> None:
        with patch.object(
            sender, "load_branding", return_value=onyx_branding()
        ) as load:
            send_required_email("someone@example.com", EMAIL, {"name": "Ada"})

        load.assert_called_once_with(signed_out=True)
        recipient, rendered = send.call_args.args
        expected = EMAIL.render({"name": "Ada"}, onyx_branding(), "someone@example.com")
        assert recipient == "someone@example.com"
        assert rendered == expected
        assert rendered.unsubscribe_url is None
        assert "Sent to someone@example.com." in rendered.text

    def test_passes_the_copies_the_files_and_the_branding_through(
        self, send: MagicMock
    ) -> None:
        file = EmailAttachment(filename="a.lic", content=b"x")
        branding = onyx_branding().model_copy(update={"name": "Acme"})

        send_required_email(
            "ada@example.com",
            EMAIL,
            {"name": "Ada"},
            branding=branding,
            cc=["sam@example.com"],
            attachments=[file],
            archive=False,
        )

        assert send.call_args.kwargs == {
            "archive": False,
            "cc": ["sam@example.com"],
            "attachments": [file],
        }
        assert 'alt="Acme"' in send.call_args.args[1].html

    def test_an_optional_email_is_refused(self, send: MagicMock) -> None:
        with pytest.raises(ValueError, match="Bug: nudge is optional"):
            send_required_email("ada@example.com", OPTIONAL, {"name": "Ada"})

        send.assert_not_called()


@pytest.mark.usefixtures("kv")
class TestOptional:
    def test_carries_the_persons_unsubscribe_link(self, send: MagicMock) -> None:
        user_id = uuid4()
        with patch.object(sender, "unsubscribe_url", return_value="https://x/u") as url:
            outcome = send_optional_email(
                user_id, "ada@example.com", OPTIONAL, {"name": "Ada"}
            )

        assert outcome is EmailOutcome.SENT
        url.assert_called_once_with(user_id)
        recipient, rendered = send.call_args.args
        assert recipient == "ada@example.com"
        assert rendered.unsubscribe_url == "https://x/u"
        assert "Unsubscribe: https://x/u" in rendered.text

    def test_is_not_sent_after_an_opt_out(self, send: MagicMock) -> None:
        user_id = uuid4()
        opt_out(user_id, datetime.now(timezone.utc))

        outcome = send_optional_email(
            user_id, "ada@example.com", OPTIONAL, {"name": "Ada"}
        )

        assert outcome is EmailOutcome.OPTED_OUT
        send.assert_not_called()

    def test_a_required_email_is_refused(self, send: MagicMock) -> None:
        with pytest.raises(ValueError, match="Bug: welcome is required"):
            send_optional_email(uuid4(), "ada@example.com", EMAIL, {"name": "Ada"})

        send.assert_not_called()
