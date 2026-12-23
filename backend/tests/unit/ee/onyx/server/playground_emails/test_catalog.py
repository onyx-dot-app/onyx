"""The playground's sign-up emails: each one links to the sign-in page, says
why it was sent, and ends by saying the person can ignore it, since the
address may not be theirs."""

import pytest

from ee.onyx.server.playground_emails.catalog import (
    ACCOUNT_REASON,
    READY,
    SIGN_IN_PATH,
    SIGNUP_FULL,
    SIGNUPS_OPEN,
)
from onyx.server.features.email_layout.branding import onyx_branding
from onyx.server.features.lifecycle_emails.models import EmailDefinition

NOT_YOU = "If you did not sign up for the Onyx Playground, you can ignore this email."


@pytest.mark.parametrize(
    "email", [READY, SIGNUP_FULL, SIGNUPS_OPEN], ids=lambda email: email.key
)
def test_links_to_sign_in_and_ends_with_the_not_you_line(
    email: EmailDefinition,
) -> None:
    rendered = email.render({}, onyx_branding(), "ada@example.com")

    assert "{recipient}" in email.reason and email.preheader
    assert SIGN_IN_PATH in rendered.text
    assert SIGN_IN_PATH in rendered.html
    assert rendered.text.split("\n\n")[-2] == NOT_YOU
    assert f">{NOT_YOU}</p>" in rendered.html


def test_only_the_ready_email_says_a_workspace_was_created() -> None:
    assert READY.reason == ACCOUNT_REASON
    for refused in (SIGNUP_FULL, SIGNUPS_OPEN):
        assert "workspace was created" not in refused.reason
        assert "asked to sign up" in refused.reason
