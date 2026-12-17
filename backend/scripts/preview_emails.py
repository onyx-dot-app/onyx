"""Renders every lifecycle and account email with sample values into a folder
of HTML files, to check the layout in a browser in light and dark mode. Needs
no database.

Usage, from the repo root:
    PYTHONPATH=backend uv run python backend/scripts/preview_emails.py [--out DIR]

Without --out it writes to a new private temporary folder and prints its path.

The footer reads the same settings as a deployment, such as
EMAIL_SENDER_IDENTITY, so set them to preview a deployment's footer.
"""

import argparse
import tempfile
from html import escape
from pathlib import Path
from types import SimpleNamespace
from typing import cast

from sqlalchemy.orm import Session

from ee.onyx.server.playground_emails.catalog import READY, SIGNUP_FULL, SIGNUPS_OPEN
from ee.onyx.server.playground_emails.trial_emails import CRAFT_PROMPTS, TRIAL_EMAILS
from onyx.auth.email_utils import (
    build_forgot_password_email,
    build_magic_link_email,
    build_subscription_cancellation_email,
    build_user_email_invite,
    build_user_verification_email,
)
from onyx.db.models import User
from onyx.server.features.email_layout.branding import onyx_branding
from onyx.server.features.email_layout.models import RenderedEmail
from onyx.server.features.lifecycle_emails.models import EmailDefinition, PromptLinks
from onyx.server.features.suggested_questions.models import UseCase

RECIPIENT = "ada@acme.com"
SAMPLE_QUESTIONS = [
    "What is our parental leave policy?",
    "Who approves time-off requests?",
    "How do I submit an expense report?",
]
SAMPLE_FIELDS = {
    "domain": "@acme.com",
    "prompt": CRAFT_PROMPTS[UseCase.HR],
    "end_date": "28 December 2026",
    "delete_date": "4 January 2027",
}


def _with_sample_data(email: EmailDefinition) -> EmailDefinition:
    """The email with its data blocks resolved from sample values."""
    body = tuple(
        block.model_copy(update={"source": lambda *_: SAMPLE_QUESTIONS})
        if isinstance(block, PromptLinks)
        else block
        for block in email.body
    )
    person = cast(User, SimpleNamespace(email=RECIPIENT))
    return email.model_copy(update={"body": body}).resolve(cast(Session, None), person)


def _all_emails() -> dict[str, RenderedEmail]:
    lifecycle = [READY, SIGNUP_FULL, SIGNUPS_OPEN, *TRIAL_EMAILS.emails]
    emails = {
        email.key: _with_sample_data(email).render(
            SAMPLE_FIELDS, onyx_branding(), RECIPIENT
        )
        for email in lifecycle
    }
    link = "https://cloud.onyx.app/auth/magic-link?token=sample"
    emails |= {
        "invite": build_user_email_invite(onyx_branding(), RECIPIENT, "sam@acme.com"),
        "reset_password": build_forgot_password_email(
            onyx_branding(), RECIPIENT, "sample-token", "tenant_sample"
        ),
        "verify_email": build_user_verification_email(
            onyx_branding(), RECIPIENT, "sample-token", new_organization=True
        ),
        "magic_link": build_magic_link_email(onyx_branding(), RECIPIENT, link, 15),
        "subscription_canceled": build_subscription_cancellation_email(
            onyx_branding(), RECIPIENT
        ),
    }
    return emails


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    given: Path | None = parser.parse_args().out
    out = given or Path(tempfile.mkdtemp(prefix="email-preview-"))
    out.mkdir(parents=True, exist_ok=True)

    for cid, data in onyx_branding().images():
        (out / cid).write_bytes(data)

    emails = _all_emails()
    links = []
    for key, rendered in emails.items():
        (out / f"{key}.html").write_text(rendered.html.replace('src="cid:', 'src="'))
        (out / f"{key}.txt").write_text(rendered.text)
        links.append(
            f'<li><a href="{key}.html">{escape(rendered.subject)}</a> '
            f'(<a href="{key}.txt">text</a>)</li>'
        )
    (out / "index.html").write_text(f"<ul>{''.join(links)}</ul>")
    print(f"Wrote {len(emails)} emails to {out}/index.html")


if __name__ == "__main__":
    main()
