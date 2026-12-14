"""The playground's trial emails, which the playground email job picks: the
nudges along the trial."""

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from ee.onyx.server.playground_emails.catalog import with_footer
from onyx.db.connector_credential_pair import has_indexed_added_cc_pairs
from onyx.db.models import User
from onyx.db.playground_checklist import (
    has_asked_question,
    has_cited_own_document,
    has_published_file,
    has_teammate,
)
from onyx.microvm.availability import sandbox_tools_available
from onyx.server.features.lifecycle_emails.models import (
    Button,
    EmailSequence,
    FromStart,
    Paragraph,
    PromptLinks,
    RangedConditionedEmail,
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


def trial_email_fields(creator: User) -> dict[str, str]:
    """The values the trial emails' placeholders take."""
    return {
        "domain": "@" + creator.email.rsplit("@", 1)[-1],
        "prompt": CRAFT_PROMPTS[use_case_for(creator)],
    }


TRIAL_EMAILS = EmailSequence(
    name="playground_trial",
    emails=(
        RangedConditionedEmail(
            key="day1_questions",
            subject="Your documents are indexed",
            heading="Your documents are ready",
            range=FromStart(from_day=1, to_day=3),
            condition=lambda db_session, user: (
                has_indexed_added_cc_pairs(db_session)
                and not has_asked_question(db_session, user.id)
            ),
            body=with_footer(
                Paragraph(
                    text="Your first source is indexed, so Onyx can answer from it."
                ),
                PromptLinks(
                    intro="Try one of these:",
                    source=suggested_questions_for,
                    as_buttons=True,
                ),
                Paragraph(text="Or ask anything you like."),
                Button(label="Open Onyx", path="/app"),
            ),
        ),
        RangedConditionedEmail(
            key="day3_howto",
            subject="Get your first answer from your own documents",
            heading="Ask about something in your documents",
            range=FromStart(from_day=3, to_day=7),
            condition=lambda db_session, user: (
                not has_cited_own_document(db_session, user.id)
            ),
            body=with_footer(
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
            heading="Make your first file",
            range=FromStart(from_day=3, to_day=7),
            condition=lambda db_session, user: (
                has_cited_own_document(db_session, user.id)
                and not has_published_file(db_session, user.id)
                and sandbox_tools_available()
            ),
            body=with_footer(
                Paragraph(
                    text='Onyx can make files from what you connected. Try this: "{prompt}"'
                ),
                Button(label="Make it", path="/app?user-prompt={prompt}"),
            ),
        ),
        RangedConditionedEmail(
            key="day7_invite",
            subject="Invite a teammate",
            heading="Onyx is better with your team",
            range=FromStart(from_day=7, to_day=11),
            condition=lambda db_session, user: (
                has_cited_own_document(db_session, user.id)
                and not has_teammate(db_session)
            ),
            body=with_footer(
                Paragraph(
                    text="Colleagues with a {domain} email can join your workspace and "
                    "ask about the same documents."
                ),
                Button(label="Invite a teammate", path="/admin/users"),
            ),
        ),
    ),
)
