"""The playground's sign-up emails. Each one links to the sign-in page."""

from pydantic import BaseModel, ConfigDict

from onyx.auth.email_utils import build_html_email, send_email
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.configs.constants import ONYX_DEFAULT_APPLICATION_NAME
from onyx.server.runtime.onyx_runtime import OnyxRuntime


class PlaygroundEmail(BaseModel):
    model_config = ConfigDict(frozen=True)

    subject: str
    heading: str
    body: str
    button: str


# A new workspace was built for the person.
PLAYGROUND_READY_EMAIL = PlaygroundEmail(
    subject="Your Onyx Playground is ready",
    heading="Your workspace is ready",
    body=(
        "Your Onyx Playground workspace is set up. Sign in to connect a source "
        "and ask your first question."
    ),
    button="Sign in",
)

# Today's sign-ups reached the daily cap.
PLAYGROUND_SIGNUP_FULL_EMAIL = PlaygroundEmail(
    subject="We got your Onyx Playground request",
    heading="Today's sign-ups are full",
    body=(
        "We received your request to try the Onyx Playground, but today's "
        "sign-ups are full. Sign-ups reopen tomorrow at 00:00 UTC. Come back "
        "then and sign up again."
    ),
    button="Go to sign in",
)

# The day after a refusal, once the pool has workspaces.
PLAYGROUND_SIGNUPS_OPEN_EMAIL = PlaygroundEmail(
    subject="Onyx Playground: workspaces are available",
    heading="Workspaces are available",
    body=(
        "Sign-ups for the Onyx Playground are open again. Come and sign up to "
        "get your workspace."
    ),
    button="Sign up",
)

_FOOTER = "If you did not sign up for the Onyx Playground, you can ignore this email."


def build_playground_email(email: PlaygroundEmail, link: str) -> tuple[str, str]:
    """Plain-text and HTML bodies of a playground sign-up email."""
    html_content = build_html_email(
        ONYX_DEFAULT_APPLICATION_NAME,
        email.heading,
        f"<p>{email.body}</p><p>{_FOOTER}</p>",
        email.button,
        link,
    )
    text_content = f"{email.body}\n{link}\n{_FOOTER}\n"
    return text_content, html_content


def send_playground_email(user_email: str, email: PlaygroundEmail) -> None:
    text_content, html_content = build_playground_email(
        email, f"{WEB_DOMAIN}/auth/login"
    )
    # The person has no workspace yet, so the deployment's own logo applies.
    logo = OnyxRuntime.get_emailable_logo(workspace_branding=False)
    send_email(
        user_email,
        email.subject,
        html_content,
        text_content,
        inline_png=("logo.png", logo.data),
    )
