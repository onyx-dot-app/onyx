"""The playground's trial emails: when each one's condition holds, the values
their placeholders take, the questions on day 1, and which email a creator
gets on which day of a whole trial."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from ee.onyx.email.playground import trial as trial_module
from ee.onyx.email.playground.trial import (
    CRAFT_PROMPTS,
    TRIAL_EMAILS,
    suggested_questions_for,
    trial_email_fields,
)
from onyx.email.definition import EmailDefinition
from onyx.email.layout.branding import onyx_branding
from onyx.email.layout.models import RenderedEmail
from onyx.email.lifecycle import engine
from onyx.email.lifecycle.engine import DAY, lifecycle_emails_due, run_lifecycle_emails
from onyx.email.lifecycle.models import ConditionedEmail, EmailSequence, Period
from onyx.email.models import EmailOutcome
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
# The tests run the job every 30 minutes, more often than it runs in cloud.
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
        monkeypatch.setattr(trial_module, name, lambda *_args, fact=fact: state[fact])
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
    monkeypatch.setattr(trial_module, "use_case_for", lambda _user: use_case)

    assert trial_email_fields(USER, TRIAL.end, DELETE_AT) == {
        "domain": "@acme.com",
        "prompt": CRAFT_PROMPTS[use_case],
        "end_date": "15 January 2026",
        "delete_date": "22 January 2026",
    }


def test_without_a_delete_date_the_data_goes_a_week_after_the_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(trial_module, "use_case_for", lambda _user: UseCase.HR)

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
    monkeypatch.setattr(trial_module, "get_suggestions", get_suggestions)
    monkeypatch.setattr(trial_module, "get_current_tenant_id", lambda: "tenant")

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
        trial_module,
        "get_suggestions",
        lambda *_args, **_kwargs: PersonSuggestions(
            questions=[ShownQuestion(id="1", message="What is new?", private=False)],
            state=SuggestionsState.READY,
        ),
    )
    monkeypatch.setattr(trial_module, "get_current_tenant_id", lambda: "tenant")
    monkeypatch.setattr(trial_module, "use_case_for", lambda _user: UseCase.HR)


def _render(email: EmailDefinition) -> RenderedEmail:
    return email.resolve(DB, USER).render(
        trial_email_fields(USER, TRIAL.end, DELETE_AT), onyx_branding(), USER.email
    )


@pytest.mark.usefixtures("person_data")
@pytest.mark.parametrize("email", TRIAL_EMAILS.emails, ids=lambda email: email.key)
def test_every_trial_email_renders_with_its_fields(email: EmailDefinition) -> None:
    rendered = _render(email)

    assert rendered.subject and email.preheader
    assert email.reason.format(recipient=USER.email) in rendered.text


def test_the_nudges_are_optional_and_say_they_are_trial_emails() -> None:
    nudges = {"day1_questions", "day3_howto", "day3_craft", "day7_invite"}

    for email in TRIAL_EMAILS.emails:
        assert email.optional is (email.key in nudges)
        assert ("during your trial" in email.reason) is (email.key in nudges)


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
    rendered = _render(BY_KEY[key])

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


@pytest.fixture
def in_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sent records in memory, and sends that go nowhere."""
    fake_sent_records(monkeypatch)
    monkeypatch.setattr(
        engine, "send_optional_email", MagicMock(return_value=EmailOutcome.SENT)
    )
    monkeypatch.setattr(engine, "send_required_email", MagicMock())


def _run_every_step(
    sequence: EmailSequence, trial: Period, start: datetime, end: datetime
) -> list[tuple[str, timedelta]]:
    """Runs the engine as the job does, every ``STEP`` from ``start`` to
    ``end``; returns each email sent, with the time since the trial start."""
    fields = trial_email_fields(USER, trial.end, None)
    sent: list[tuple[str, timedelta]] = []
    now = start
    while now < end:
        if lifecycle_emails_due(USER.id, sequence, trial, now):
            key = run_lifecycle_emails(DB, USER, sequence, trial, now, fields)
            if key is not None:
                sent.append((key, now - trial.start))
        now += STEP
    return sent


@pytest.mark.usefixtures("person_data", "in_memory")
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
    changes: dict[str, bool],
    trial_days: int,
    timeline: list[tuple[str, timedelta]],
) -> None:
    """Each email goes on the first run of its day, the ending emails follow
    the trial's end, and nothing goes after the read-only week."""
    facts.update(changes)
    trial = Period(start=TRIAL.start, end=TRIAL.start + trial_days * DAY)

    sent = _run_every_step(TRIAL_EMAILS, trial, trial.start, trial.end + 8 * DAY)

    assert sent == timeline


@pytest.mark.usefixtures("facts", "person_data", "in_memory")
def test_a_creator_who_finished_the_nudges_still_gets_the_ending_emails() -> None:
    """A record that the nudges alone marked finished, before the ending
    emails were added, still gets them."""
    nudges = EmailSequence(
        name=TRIAL_EMAILS.name,
        emails=tuple(e for e in TRIAL_EMAILS.emails if e.key.startswith("day")),
    )
    ending_starts = TRIAL.end - 3 * DAY
    _run_every_step(nudges, TRIAL, TRIAL.start, ending_starts + STEP)
    assert not lifecycle_emails_due(USER.id, nudges, TRIAL, ending_starts)

    sent = _run_every_step(TRIAL_EMAILS, TRIAL, ending_starts, TRIAL.end + 8 * DAY)

    assert sent == _ending(14)


@pytest.mark.usefixtures("facts", "person_data", "in_memory")
def test_an_extension_after_the_last_email_sends_the_ones_that_never_went() -> None:
    """A workspace first reached in its read-only week gets only the ended
    email. When sales then extends the trial, the two earlier ending emails go
    before the new end."""
    first_run = TRIAL.end + DAY / 2

    assert _run_every_step(TRIAL_EMAILS, TRIAL, first_run, first_run + STEP) == [
        ("ended", 14 * DAY + DAY / 2)
    ]

    extended = Period(start=TRIAL.start, end=TRIAL.end + 14 * DAY)
    sent = _run_every_step(
        TRIAL_EMAILS, extended, first_run + STEP, extended.end + 8 * DAY
    )

    assert sent == [("ends_in_3_days", 25 * DAY), ("ends_tomorrow", 27 * DAY)]
