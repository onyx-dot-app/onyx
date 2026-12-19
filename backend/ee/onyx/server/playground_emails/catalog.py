"""The playground's sign-up emails, and the footer every playground email
ends with."""

from onyx.server.features.lifecycle_emails.models import (
    Block,
    Button,
    DataBlock,
    EmailDefinition,
    Paragraph,
)

SIGN_IN_PATH = "/auth/login"

_FOOTER = Paragraph(
    text="If you did not sign up for the Onyx Playground, you can ignore this email."
)


def with_footer(*blocks: Block | DataBlock) -> tuple[Block | DataBlock, ...]:
    return (*blocks, _FOOTER)


# A new workspace was built for the person during sign-up.
READY = EmailDefinition(
    key="ready",
    subject="Your Onyx Playground is ready",
    heading="Your workspace is ready",
    body=with_footer(
        Paragraph(
            text="Your Onyx Playground workspace is set up. Sign in to connect "
            "a source and ask your first question."
        ),
        Button(label="Sign in", path=SIGN_IN_PATH),
    ),
)

# Today's sign-ups reached the daily cap.
SIGNUP_FULL = EmailDefinition(
    key="signup_full",
    subject="We got your Onyx Playground request",
    heading="Today's sign-ups are full",
    body=with_footer(
        Paragraph(
            text="We received your request to try the Onyx Playground, but "
            "today's sign-ups are full. Come back tomorrow and sign up again."
        ),
        Button(label="Go to sign in", path=SIGN_IN_PATH),
    ),
)

# The day after a refusal, once the pool has workspaces.
SIGNUPS_OPEN = EmailDefinition(
    key="signups_open",
    subject="Onyx Playground: workspaces are available",
    heading="Workspaces are available",
    body=with_footer(
        Paragraph(
            text="Sign-ups for the Onyx Playground are open again. Come and "
            "sign up to get your workspace."
        ),
        Button(label="Sign up", path=SIGN_IN_PATH),
    ),
)
