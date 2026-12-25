"""The account emails: invite, password reset, verification, magic link and
subscription cancellation, laid out by the email layout."""

from onyx.configs.app_configs import (
    EMAIL_FROM,
    MAGIC_LINK_TTL_SECONDS,
)
from onyx.db.models import User
from onyx.email.layout.blocks import Button, Note, Paragraph, literal
from onyx.email.layout.branding import load_branding
from onyx.email.layout.layout import render_email
from onyx.email.layout.models import Branding, Footer, RenderedEmail
from onyx.email.transport import send_rendered_email
from shared_configs.configs import MULTI_TENANT


def build_subscription_cancellation_email(
    branding: Branding, user_email: str
) -> RenderedEmail:
    return render_email(
        branding,
        subject="Your {app} subscription has been canceled",
        heading="Subscription canceled",
        blocks=[
            Paragraph(text="We're sorry to see you go."),
            Paragraph(
                text="Your subscription has been canceled and will end on your "
                "next billing date. If you change your mind, you can always come back."
            ),
            Button(label="Renew subscription", path="https://www.onyx.app/pricing"),
        ],
        fields={},
        footer=Footer(
            recipient=user_email,
            reason="Sent to {recipient} because the subscription for this address "
            "was canceled.",
        ),
    )


def send_subscription_cancellation_email(user_email: str) -> None:
    rendered = build_subscription_cancellation_email(load_branding(), user_email)
    send_rendered_email(user_email, rendered)


def build_user_email_invite(
    branding: Branding, user_email: str, inviter_email: str
) -> RenderedEmail:
    how = "set a password or sign in with Google" if MULTI_TENANT else "set a password"
    return render_email(
        branding,
        subject="Invitation to join {app}",
        heading="You've been invited",
        blocks=[
            Paragraph(text="{inviter} invited you to join an organization on {app}."),
            Paragraph(text=f"Click the button below to {how} and finish signing up."),
            Button(label="Join organization", path="/auth/signup?email={email}"),
        ],
        fields={"inviter": inviter_email, "email": user_email},
        footer=Footer(
            recipient=user_email,
            reason="Sent to {recipient} because someone invited this address.",
        ),
    )


def send_user_email_invite(user_email: str, current_user: User) -> None:
    rendered = build_user_email_invite(load_branding(), user_email, current_user.email)
    send_rendered_email(user_email, rendered)


def build_forgot_password_email(
    branding: Branding, user_email: str, token: str
) -> RenderedEmail:
    return render_email(
        branding,
        subject="Reset your {app} password",
        heading="Reset your password",
        blocks=[
            Paragraph(
                text="Click the button below to reset your password. "
                "The link expires in 24 hours."
            ),
            Button(label="Reset password", path="/auth/reset-password?token={token}"),
        ],
        fields={"token": token},
        footer=Footer(
            recipient=user_email,
            reason="Sent to {recipient} because a password reset was requested "
            "for this address.",
        ),
    )


def send_forgot_password_email(
    user_email: str,
    token: str,
    mail_from: str = EMAIL_FROM,
) -> None:
    rendered = build_forgot_password_email(load_branding(), user_email, token)
    # The link resets the password, so it stays out of the archive copies.
    send_rendered_email(user_email, rendered, mail_from, archive=False)


def build_user_verification_email(
    branding: Branding, user_email: str, token: str, new_organization: bool
) -> RenderedEmail:
    path = "/auth/verify-email?token={token}"
    if new_organization:
        path += "&first_user=true"
    return render_email(
        branding,
        subject="{app} email verification",
        heading="Verify your email",
        blocks=[
            Paragraph(text="Click the button below to verify your email address."),
            Button(label="Verify email", path=path, show_url=True),
        ],
        fields={"token": token},
        footer=Footer(
            recipient=user_email,
            reason="Sent to {recipient} because this address was used to sign up.",
        ),
    )


def send_user_verification_email(
    user_email: str,
    token: str,
    new_organization: bool = False,
    mail_from: str = EMAIL_FROM,
) -> None:
    rendered = build_user_verification_email(
        load_branding(), user_email, token, new_organization
    )
    send_rendered_email(user_email, rendered, mail_from)


def build_magic_link_email(
    branding: Branding, user_email: str, link: str, minutes_valid: int
) -> RenderedEmail:
    """The sign-in link email."""
    return render_email(
        branding,
        subject="Sign in to {app}",
        heading="Sign in to {app}",
        blocks=[
            Paragraph(
                text="Click the button below to sign in to {app}. "
                "The link works once and expires in {minutes} minutes."
            ),
            Button(label="Sign in", path=literal(link)),
            Note(
                text="If you did not ask for this email, you can ignore it. "
                "Nothing happens until the link is clicked."
            ),
        ],
        fields={"minutes": str(minutes_valid)},
        footer=Footer(
            recipient=user_email,
            reason="Sent to {recipient} because a sign-in link was requested for "
            "this address.",
        ),
    )


def send_magic_link_email(
    user_email: str, link: str, mail_from: str = EMAIL_FROM
) -> None:
    branding = load_branding(signed_out=True)
    minutes_valid = max(1, MAGIC_LINK_TTL_SECONDS // 60)
    rendered = build_magic_link_email(branding, user_email, link, minutes_valid)
    # The link signs the recipient in. An archive copy would let anyone who
    # reads the archive do the same.
    send_rendered_email(user_email, rendered, mail_from, archive=False)
