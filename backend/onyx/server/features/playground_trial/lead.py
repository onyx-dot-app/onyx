"""A "Talk to sales" lead from the playground: what the admin asked, who they
are and how the workspace used the trial, sent to the sales inbox. Replies go
to the admin."""

from datetime import datetime
from enum import StrEnum
from html import escape

from pydantic import BaseModel
from sqlalchemy.orm import Session

from onyx.auth.email_utils import build_html_email, send_email
from onyx.auth.invited_users import get_invited_users
from onyx.db.document import count_documents
from onyx.db.models import User
from onyx.db.usage import count_connectors, count_workspace_messages
from onyx.db.users import get_total_filtered_users_count
from onyx.server.features.playground_onboarding.models import PlaygroundOnboarding
from onyx.server.features.playground_onboarding.store import load_onboarding
from onyx.server.features.playground_trial.trial_settings import trial_end
from onyx.server.runtime.onyx_runtime import OnyxRuntime
from shared_configs.configs import PLAYGROUND_SALES_EMAIL

NOT_ANSWERED = "not answered"
# The sender's name in the lead email's header and footer.
_EMAIL_APP_NAME = "Onyx Playground"


class SalesLeadKind(StrEnum):
    # The admin booked a call on the cal.com page.
    CALL = "call"
    # The admin asked for an email reply.
    EMAIL = "email"


class SalesLead(BaseModel):
    kind: SalesLeadKind
    # Where in the app the admin opened the panel, such as "caps-notice".
    source: str | None
    message: str | None
    user_email: str
    company: str
    answers: dict[str, str]
    trial_end: datetime | None
    days_left: int | None
    active_users: int
    invited_users: int
    sources: int
    documents: int
    messages: int


def _answers(record: PlaygroundOnboarding | None) -> dict[str, str]:
    """The onboarding answers in plain words, in the order they were asked."""
    labels = ("Role", "Team size", "Use case", "Industry")
    if record is None:
        return dict.fromkeys(labels, NOT_ANSWERED)
    # The answers are StrEnums, whose str() is the value.
    values = (record.role, record.team_size, record.use_case, record.industry)
    return {
        label: NOT_ANSWERED if value is None else str(value).replace("_", " ")
        for label, value in zip(labels, values, strict=True)
    }


def build_sales_lead(
    db_session: Session,
    *,
    user: User,
    kind: SalesLeadKind,
    message: str | None,
    source: str | None,
    now: datetime,
) -> SalesLead:
    record = load_onboarding()
    domain = user.email.rsplit("@", 1)[-1]
    company = (
        record.company.company_name
        if record and record.company and record.company_confirmed is not False
        else domain
    )
    ends = trial_end()
    return SalesLead(
        kind=kind,
        source=source,
        message=message,
        user_email=user.email,
        company=company,
        answers=_answers(record),
        trial_end=ends,
        days_left=(ends.date() - now.date()).days if ends else None,
        active_users=get_total_filtered_users_count(db_session, is_active_filter=True),
        invited_users=len(get_invited_users()),
        sources=count_connectors(db_session),
        documents=count_documents(db_session),
        messages=count_workspace_messages(db_session),
    )


def _facts(lead: SalesLead) -> list[tuple[str, str]]:
    """The lead's facts, in the order sales reads them."""
    trial = (
        f"{lead.days_left} days left, ends {lead.trial_end:%Y-%m-%d}"
        if lead.trial_end is not None
        else "unknown"
    )
    return [
        ("Who", lead.user_email),
        ("Company", lead.company),
        *lead.answers.items(),
        ("Opened from", lead.source or "unknown"),
        ("Trial", trial),
        ("Users", f"{lead.active_users} active, {lead.invited_users} invited"),
        ("Sources connected", str(lead.sources)),
        ("Documents indexed", str(lead.documents)),
        ("Messages sent", str(lead.messages)),
    ]


def _asks(lead: SalesLead) -> str:
    return (
        "booked a call"
        if lead.kind == SalesLeadKind.CALL
        else "asked for an email reply"
    )


def render_sales_lead(lead: SalesLead) -> tuple[str, str, str]:
    """The subject, the plain-text body and the HTML body. Everything the user
    or the company lookup wrote is escaped in the HTML."""
    asks = _asks(lead)
    subject = f"Playground lead: {lead.company} {asks}"
    facts = _facts(lead)
    message = lead.message or "(no message)"

    text = "\n".join(
        [f"{lead.user_email} {asks}.", "", message, ""]
        + [f"{label}: {value}" for label, value in facts]
    )
    rows = "".join(
        f"<tr><td><b>{escape(label)}</b></td><td>{escape(value)}</td></tr>"
        for label, value in facts
    )
    html = build_html_email(
        application_name=_EMAIL_APP_NAME,
        heading=escape(subject),
        message=(
            f"<p>{escape(message).replace(chr(10), '<br>')}</p>"
            f"<table cellpadding='4'>{rows}</table>"
        ),
    )
    return subject, text, html


def send_sales_lead(lead: SalesLead) -> None:
    """Email the lead to the sales inbox; a reply goes to the admin."""
    subject, text, html = render_sales_lead(lead)
    send_email(
        PLAYGROUND_SALES_EMAIL,
        subject,
        html,
        text,
        inline_png=("logo.png", OnyxRuntime.get_emailable_logo().data),
        reply_to=lead.user_email,
    )
