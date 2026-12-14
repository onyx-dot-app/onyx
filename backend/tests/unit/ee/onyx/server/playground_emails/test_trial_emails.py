"""The playground's trial emails: when each one's condition holds, the values
their placeholders take, the questions on day 1, and which email a creator
gets on which day of a whole trial."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from ee.onyx.server.playground_emails import trial_emails
from ee.onyx.server.playground_emails.trial_emails import (
    CRAFT_PROMPTS,
    TRIAL_EMAILS,
    suggested_questions_for,
    trial_email_fields,
)
from onyx.server.features.lifecycle_emails import engine
from onyx.server.features.lifecycle_emails.engine import DAY, run_lifecycle_emails
from onyx.server.features.lifecycle_emails.models import (
    ConditionedEmail,
    EmailDefinition,
    Period,
)
from onyx.server.features.suggested_questions.models import (
    PersonSuggestions,
    ShownQuestion,
    SuggestionsState,
    UseCase,
)
from tests.unit.fakes import fake_sent_records

DB = MagicMock()

USER = MagicMock()
USER.id = uuid4()
USER.email = "ada@acme.com"

TRIAL = Period(
    start=datetime(2026, 1, 1, 9, tzinfo=timezone.utc),
    end=datetime(2026, 1, 15, 9, tzinfo=timezone.utc),
)
DELETE_AT = datetime(2026, 1, 22, 9, tzinfo=timezone.utc)
# The beat interval of the trial email job.
STEP = timedelta(minutes=30)
BY_KEY = {email.key: email for email in TRIAL_EMAILS.emails}


@pytest.fixture
def facts(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """The workspace facts the conditions read; tests flip them."""
    state = {
        "indexed": True,
        "asked": False,
        "cited": False,
        "file": False,
        "sandboxes": True,
        "teammate": False,
    }
    for name, fact in [
        ("has_indexed_added_cc_pairs", "indexed"),
        ("has_asked_question", "asked"),
        ("has_cited_own_document", "cited"),
        ("has_published_file", "file"),
        ("sandbox_tools_available", "sandboxes"),
        ("has_teammate", "teammate"),
    ]:
        monkeypatch.setattr(trial_emails, name, lambda *_args, fact=fact: state[fact])
    return state


def _holds(key: str) -> bool:
    email = BY_KEY[key]
    if not isinstance(email, ConditionedEmail):
        raise AssertionError(f"{key} has no condition")
    return email.condition(DB, USER)


@pytest.mark.parametrize(
    ("key", "changes", "holds"),
    [
        ("day1_questions", {}, True),
        ("day1_questions", {"indexed": False}, False),
        ("day1_questions", {"asked": True}, False),
        ("day3_howto", {}, True),
        ("day3_howto", {"cited": True}, False),
        ("day3_craft", {"cited": True}, True),
        ("day3_craft", {"cited": True, "file": True}, False),
        ("day3_craft", {"cited": True, "sandboxes": False}, False),
        ("day3_craft", {}, False),
        ("day7_invite", {"cited": True}, True),
        ("day7_invite", {"cited": True, "teammate": True}, False),
        ("day7_invite", {}, False),
    ],
)
def test_conditions(
    facts: dict[str, bool], key: str, changes: dict[str, bool], holds: bool
) -> None:
    facts.update(changes)

    assert _holds(key) is holds


@pytest.mark.parametrize("use_case", list(UseCase))
def test_fields_give_the_domain_and_the_use_case_prompt(
    use_case: UseCase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(trial_emails, "use_case_for", lambda _user: use_case)

    assert trial_email_fields(USER, TRIAL.end, DELETE_AT) == {
        "domain": "@acme.com",
        "prompt": CRAFT_PROMPTS[use_case],
        "end_date": "15 January 2026",
        "delete_date": "22 January 2026",
    }


def test_without_a_delete_date_the_data_goes_a_week_after_the_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(trial_emails, "use_case_for", lambda _user: UseCase.HR)

    fields = trial_email_fields(USER, TRIAL.end + timedelta(days=30), None)

    assert fields["delete_date"] == "21 February 2026"


def test_day1_shows_three_questions_read_without_side_effects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get_suggestions = MagicMock(
        return_value=PersonSuggestions(
            questions=[
                ShownQuestion(id=str(n), message=f"Question {n}?", private=False)
                for n in range(4)
            ],
            state=SuggestionsState.READY,
        )
    )
    monkeypatch.setattr(trial_emails, "get_suggestions", get_suggestions)
    monkeypatch.setattr(trial_emails, "get_current_tenant_id", lambda: "tenant")

    assert suggested_questions_for(DB, USER) == [
        "Question 0?",
        "Question 1?",
        "Question 2?",
    ]
    assert get_suggestions.call_args.kwargs["poll"] is True


@pytest.fixture
def person_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """The questions and the use case the emails read for the person."""
    monkeypatch.setattr(
        trial_emails,
        "get_suggestions",
        lambda *_args, **_kwargs: PersonSuggestions(
            questions=[ShownQuestion(id="1", message="What is new?", private=False)],
            state=SuggestionsState.READY,
        ),
    )
    monkeypatch.setattr(trial_emails, "get_current_tenant_id", lambda: "tenant")
    monkeypatch.setattr(trial_emails, "use_case_for", lambda _user: UseCase.HR)


@pytest.mark.usefixtures("person_data")
@pytest.mark.parametrize("email", TRIAL_EMAILS.emails, ids=lambda email: email.key)
def test_every_trial_email_renders_with_its_fields(email: EmailDefinition) -> None:
    rendered = email.resolve(DB, USER).render(
        trial_email_fields(USER, TRIAL.end, DELETE_AT)
    )

    assert "If you did not sign up for the Onyx Playground" in rendered.text


@pytest.mark.usefixtures("person_data")
@pytest.mark.parametrize(
    ("key", "dates"),
    [
        ("ends_in_3_days", ["15 January 2026", "22 January 2026"]),
        ("ends_tomorrow", ["15 January 2026", "22 January 2026"]),
        ("ended", ["22 January 2026"]),
    ],
)
def test_the_ending_emails_give_their_dates_and_a_way_to_sales(
    key: str, dates: list[str]
) -> None:
    rendered = (
        BY_KEY[key]
        .resolve(DB, USER)
        .render(trial_email_fields(USER, TRIAL.end, DELETE_AT))
    )

    assert all(date in rendered.text for date in dates)
    assert "/app?talk-to-sales=deep-link" in rendered.text


def test_keys_are_unique() -> None:
    assert len(BY_KEY) == len(TRIAL_EMAILS.emails)


def _ending(trial_days: int) -> list[tuple[str, timedelta]]:
    return [
        ("ends_in_3_days", (trial_days - 3) * DAY),
        ("ends_tomorrow", (trial_days - 1) * DAY),
        ("ended", trial_days * DAY),
    ]


@pytest.mark.usefixtures("person_data")
@pytest.mark.parametrize(
    ("changes", "trial_days", "timeline"),
    [
        ({}, 14, [("day1_questions", DAY), ("day3_howto", 3 * DAY), *_ending(14)]),
        (
            {"asked": True, "cited": True},
            14,
            [("day3_craft", 3 * DAY), ("day7_invite", 7 * DAY), *_ending(14)],
        ),
        ({}, 28, [("day1_questions", DAY), ("day3_howto", 3 * DAY), *_ending(28)]),
    ],
    ids=["new creator", "active creator", "extended trial"],
)
def test_a_whole_trial_runs_every_half_hour(
    facts: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, bool],
    trial_days: int,
    timeline: list[tuple[str, timedelta]],
) -> None:
    """Each email goes on the first run of its day, the ending emails follow
    the trial's end, and nothing goes after the read-only week."""
    facts.update(changes)
    fake_sent_records(monkeypatch)
    monkeypatch.setattr(engine, "send_lifecycle_email", MagicMock())
    trial = Period(start=TRIAL.start, end=TRIAL.start + trial_days * DAY)
    fields = trial_email_fields(USER, trial.end, None)

    sent: list[tuple[str, timedelta]] = []
    now = trial.start
    while now < trial.end + 8 * DAY:
        key = run_lifecycle_emails(DB, USER, TRIAL_EMAILS, trial, now, fields)
        if key is not None:
            sent.append((key, now - trial.start))
        now += STEP

    assert sent == timeline
