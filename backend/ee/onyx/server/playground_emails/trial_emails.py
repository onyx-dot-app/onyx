"""The playground's trial emails, which the playground email job picks: the
nudges along the trial and the notices at its end."""

from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from ee.onyx.server.playground_emails.catalog import ACCOUNT_REASON
from onyx.db.connector_credential_pair import has_indexed_added_cc_pairs
from onyx.db.models import User
from onyx.db.playground_checklist import (
    has_asked_question,
    has_cited_own_document,
    has_published_file,
    has_teammate,
)
from onyx.microvm.availability import sandbox_tools_available
from onyx.server.features.email_layout.blocks import Button, Paragraph
from onyx.server.features.lifecycle_emails.models import (
    AfterEnd,
    BeforeEnd,
    EmailSequence,
    FromStart,
    PromptLinks,
    RangedConditionedEmail,
    RangedEmail,
)
from onyx.server.features.suggested_questions.models import UseCase
from onyx.server.features.suggested_questions.ranking import get_suggestions
from onyx.server.features.suggested_questions.store import use_case_for
from shared_configs.contextvars import get_current_tenant_id

# The getting-started checklist's file prompts, by use case.
CRAFT_PROMPTS: dict[UseCase, str] = {
    UseCase.HR: "Make a one-page PDF of our leave policy from the handbook.",
    UseCase.ENGINEERING: (
        "Make a one-page PDF overview of our architecture from the engineering docs."
    ),
    UseCase.SUPPORT: "Make a one-page FAQ PDF from our most common help articles.",
    UseCase.SALES: "Make a one-page PDF brief on our largest account from the notes.",
    UseCase.OTHER: "Make a one-page PDF summary of the main topics in my documents.",
}

_DAY1_QUESTIONS_SHOWN = 3

# How long a workspace stays read-only after its trial: when the ended email
# may go, and the delete date when the control plane sends none.
_READ_ONLY_WEEK = timedelta(days=7)

# The footer's reason on the nudges along the trial.
_NUDGE_REASON = (
    "You're getting this because you created an Onyx Playground workspace with "
    "{recipient}. We send a few emails during your trial to help you get started."
)

_TALK_TO_SALES = Button(label="Talk to sales", path="/app?talk-to-sales=deep-link")


def suggested_questions_for(db_session: Session, user: User) -> list[str]:
    """Questions the person may open now, read without recording a visit or
    asking for new ones."""
    suggestions = get_suggestions(
        db_session,
        user,
        get_current_tenant_id(),
        seed=0,
        poll=True,
        now=datetime.now(timezone.utc),
    )
    return [q.message for q in suggestions.questions[:_DAY1_QUESTIONS_SHOWN]]


def _date(at: datetime) -> str:
    utc = at.astimezone(timezone.utc)
    return f"{utc.day} {utc:%B %Y}"


def trial_email_fields(
    creator: User, trial_end: datetime, delete_at: datetime | None
) -> dict[str, str]:
    """The values the trial emails' placeholders take."""
    return {
        "domain": "@" + creator.email.rsplit("@", 1)[-1],
        "prompt": CRAFT_PROMPTS[use_case_for(creator)],
        "end_date": _date(trial_end),
        "delete_date": _date(delete_at or trial_end + _READ_ONLY_WEEK),
    }


TRIAL_EMAILS = EmailSequence(
    name="playground_trial",
    emails=(
        RangedConditionedEmail(
            key="day1_questions",
            subject="Your documents are indexed",
            preheader="Onyx can answer from your first source now.",
            reason=_NUDGE_REASON,
            optional=True,
            heading="Your documents are ready",
            range=FromStart(from_day=1, to_day=3),
            condition=lambda db_session, user: (
                has_indexed_added_cc_pairs(db_session)
                and not has_asked_question(db_session, user.id)
            ),
            body=(
                Paragraph(
                    text="Your first source is indexed, so Onyx can answer from it."
                ),
                PromptLinks(
                    intro="Try one of these:",
                    source=suggested_questions_for,
                    as_chips=True,
                    outro="Or ask anything you like.",
                ),
                Button(label="Open Onyx", path="/app"),
            ),
        ),
        RangedConditionedEmail(
            key="day3_howto",
            subject="Get your first answer from your own documents",
            preheader="Click a citation to see the exact source.",
            reason=_NUDGE_REASON,
            optional=True,
            heading="Ask about something in your documents",
            range=FromStart(from_day=3, to_day=7),
            condition=lambda db_session, user: (
                not has_cited_own_document(db_session, user.id)
            ),
            body=(
                Paragraph(
                    text="Ask a question that your documents answer. Then click a "
                    "citation under the answer to see the exact source. That is the "
                    "moment Onyx earns its keep."
                ),
                Button(label="Ask a question", path="/app"),
            ),
        ),
        RangedConditionedEmail(
            key="day3_craft",
            subject="Make something from your documents",
            preheader="Onyx can turn what you connected into a file.",
            reason=_NUDGE_REASON,
            optional=True,
            heading="Make your first file",
            range=FromStart(from_day=3, to_day=7),
            condition=lambda db_session, user: (
                has_cited_own_document(db_session, user.id)
                and not has_published_file(db_session, user.id)
                and sandbox_tools_available()
            ),
            body=(
                Paragraph(
                    text='Onyx can make files from what you connected. Try this: "{prompt}"'
                ),
                Button(label="Make it", path="/app?user-prompt={prompt}"),
            ),
        ),
        RangedConditionedEmail(
            key="day7_invite",
            subject="Invite a teammate",
            preheader="Colleagues can join and ask about the same documents.",
            reason=_NUDGE_REASON,
            optional=True,
            heading="Onyx is better with your team",
            range=FromStart(from_day=7, to_day=11),
            condition=lambda db_session, user: (
                has_cited_own_document(db_session, user.id)
                and not has_teammate(db_session)
            ),
            body=(
                Paragraph(
                    text="Colleagues with a {domain} email can join your workspace and "
                    "ask about the same documents."
                ),
                Button(label="Invite a teammate", path="/admin/users"),
            ),
        ),
        RangedEmail(
            key="ends_in_3_days",
            subject="Your Onyx Playground trial ends on {end_date}",
            preheader="Read-only after that until {delete_date}.",
            reason=ACCOUNT_REASON,
            heading="Your trial ends on {end_date}",
            range=BeforeEnd(from_days_before=3, to_days_before=1),
            body=(
                Paragraph(
                    text="After that your workspace is read-only until {delete_date}, "
                    "then its data is deleted. Want more time, or Onyx for your "
                    "company? Talk to sales."
                ),
                _TALK_TO_SALES,
            ),
        ),
        RangedEmail(
            key="ends_tomorrow",
            subject="Your Onyx Playground trial ends within a day",
            preheader="Read-only from {end_date} until {delete_date}.",
            reason=ACCOUNT_REASON,
            heading="Your trial ends on {end_date}",
            range=BeforeEnd(from_days_before=1, to_days_before=0),
            body=(
                Paragraph(
                    text="From {end_date} your workspace is read-only until "
                    "{delete_date}, then its data is deleted. Talk to sales to keep "
                    "going."
                ),
                _TALK_TO_SALES,
            ),
        ),
        RangedEmail(
            key="ended",
            subject="Your Onyx Playground trial has ended",
            preheader="Read-only until {delete_date}, then the data is deleted.",
            reason=ACCOUNT_REASON,
            heading="Your trial has ended",
            range=AfterEnd(from_day=0, to_day=_READ_ONLY_WEEK.days),
            body=(
                Paragraph(
                    text="Your workspace is read-only until {delete_date}. After that "
                    "its data is deleted. Talk to sales to keep your workspace or get "
                    "Onyx for your company."
                ),
                _TALK_TO_SALES,
            ),
        ),
    ),
)
