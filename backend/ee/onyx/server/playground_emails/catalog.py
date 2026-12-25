"""The playground's sign-up emails, and the footer sentence of every playground
email about the person's account."""

from onyx.server.features.email_layout.blocks import Button, Note, Paragraph
from onyx.server.features.lifecycle_emails.models import EmailDefinition

SIGN_IN_PATH = "/auth/login"

# The footer's reason on an email about the person's own workspace.
ACCOUNT_REASON = (
    "Sent to {recipient} because an Onyx Playground workspace was created with "
    "this address."
)
# The footer's reason on a reply to a sign-up that got no workspace yet.
_SIGNUP_REQUEST_REASON = (
    "Sent to {recipient} because this address asked to sign up for the Onyx Playground."
)

# The sign-up emails go to an address that may not be the person's own.
_NOT_YOU = Note(
    text="If you did not sign up for the Onyx Playground, you can ignore this email."
)

# A new workspace was built for the person during sign-up.
READY = EmailDefinition(
    key="ready",
    subject="Your Onyx Playground is ready",
    preheader="Sign in to connect a source and ask your first question.",
    heading="Your workspace is ready",
    reason=ACCOUNT_REASON,
    body=(
        Paragraph(
            text="Your Onyx Playground workspace is set up. Sign in to connect "
            "a source and ask your first question."
        ),
        Button(label="Sign in", path=SIGN_IN_PATH),
        _NOT_YOU,
    ),
)

# Today's sign-ups reached the daily cap.
SIGNUP_FULL = EmailDefinition(
    key="signup_full",
    subject="We got your Onyx Playground request",
    preheader="Sign-ups are full today. Come back tomorrow.",
    heading="Today's sign-ups are full",
    reason=_SIGNUP_REQUEST_REASON,
    body=(
        Paragraph(
            text="We received your request to try the Onyx Playground, but "
            "today's sign-ups are full. Come back tomorrow and sign up again."
        ),
        Button(label="Go to sign in", path=SIGN_IN_PATH),
        _NOT_YOU,
    ),
)

# The day after a refusal, once the pool has workspaces.
SIGNUPS_OPEN = EmailDefinition(
    key="signups_open",
    subject="Onyx Playground: workspaces are available",
    preheader="Sign up now to get your workspace.",
    heading="Workspaces are available",
    reason=_SIGNUP_REQUEST_REASON,
    body=(
        Paragraph(
            text="Sign-ups for the Onyx Playground are open again. Come and "
            "sign up to get your workspace."
        ),
        Button(label="Sign up", path=SIGN_IN_PATH),
        _NOT_YOU,
    ),
)
