"""The playground's emails."""

from onyx.server.features.lifecycle_emails.definitions import (
    Block,
    Button,
    EmailDefinition,
    Paragraph,
)

SIGN_IN_PATH = "/auth/login"

_FOOTER = Paragraph(
    text="If you did not sign up for the Onyx Playground, you can ignore this email."
)


def _playground_email(
    *, key: str, subject: str, heading: str, body: tuple[Block, ...]
) -> EmailDefinition:
    return EmailDefinition(
        key=key, subject=subject, heading=heading, body=(*body, _FOOTER)
    )


# A new workspace was built for the person during sign-up.
READY = _playground_email(
    key="ready",
    subject="Your Onyx Playground is ready",
    heading="Your workspace is ready",
    body=(
        Paragraph(
            text="Your Onyx Playground workspace is set up. Sign in to connect "
            "a source and ask your first question."
        ),
        Button(label="Sign in", path=SIGN_IN_PATH),
    ),
)

# Today's sign-ups reached the daily cap.
SIGNUP_FULL = _playground_email(
    key="signup_full",
    subject="We got your Onyx Playground request",
    heading="Today's sign-ups are full",
    body=(
        Paragraph(
            text="We received your request to try the Onyx Playground, but "
            "today's sign-ups are full. Come back tomorrow and sign up again."
        ),
        Button(label="Go to sign in", path=SIGN_IN_PATH),
    ),
)

# The day after a refusal, once the pool has workspaces.
SIGNUPS_OPEN = _playground_email(
    key="signups_open",
    subject="Onyx Playground: workspaces are available",
    heading="Workspaces are available",
    body=(
        Paragraph(
            text="Sign-ups for the Onyx Playground are open again. Come and "
            "sign up to get your workspace."
        ),
        Button(label="Sign up", path=SIGN_IN_PATH),
    ),
)
