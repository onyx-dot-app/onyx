"""The playground's sign-up emails: each one links to the sign-in page and
ends with the playground footer."""

import pytest

from ee.onyx.server.playground_emails.catalog import (
    READY,
    SIGN_IN_PATH,
    SIGNUP_FULL,
    SIGNUPS_OPEN,
)
from onyx.server.features.lifecycle_emails.definitions import EmailDefinition

FOOTER = "If you did not sign up for the Onyx Playground, you can ignore this email."


@pytest.mark.parametrize(
    "email", [READY, SIGNUP_FULL, SIGNUPS_OPEN], ids=lambda email: email.key
)
def test_links_to_sign_in_and_ends_with_the_footer(email: EmailDefinition) -> None:
    rendered = email.render()

    assert SIGN_IN_PATH in rendered.text
    assert SIGN_IN_PATH in rendered.html
    assert rendered.text.rstrip().endswith(FOOTER)
    assert f"<p>{FOOTER}</p>" in rendered.html
