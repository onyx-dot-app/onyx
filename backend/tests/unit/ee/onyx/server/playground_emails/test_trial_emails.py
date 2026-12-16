"""The playground's trial emails: when each one's condition holds, the values
their placeholders take, and the questions on day 1."""

from unittest.mock import MagicMock

import pytest

from ee.onyx.server.playground_emails import trial_emails
from ee.onyx.server.playground_emails.trial_emails import (
    CRAFT_PROMPTS,
    TRIAL_EMAILS,
    suggested_questions_for,
    trial_email_fields,
)
from onyx.server.features.lifecycle_emails.models import (
    ConditionedEmail,
    EmailDefinition,
)
from onyx.server.features.suggested_questions.models import (
    PersonSuggestions,
    ShownQuestion,
    SuggestionsState,
    UseCase,
)

DB = MagicMock()

USER = MagicMock()
USER.email = "ada@acme.com"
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

    assert trial_email_fields(USER) == {
        "domain": "@acme.com",
        "prompt": CRAFT_PROMPTS[use_case],
    }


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


@pytest.mark.parametrize("email", TRIAL_EMAILS.emails, ids=lambda email: email.key)
def test_every_trial_email_renders_with_its_fields(
    email: EmailDefinition, monkeypatch: pytest.MonkeyPatch
) -> None:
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

    rendered = email.resolve(DB, USER).render(trial_email_fields(USER))

    assert "If you did not sign up for the Onyx Playground" in rendered.text


def test_keys_are_unique() -> None:
    assert len(BY_KEY) == len(TRIAL_EMAILS.emails)
