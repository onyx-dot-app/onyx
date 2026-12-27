from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.db.models import User
from onyx.server.features.email_layout.branding import onyx_branding
from onyx.server.features.playground_onboarding.models import (
    CompanyInfo,
    OnboardingRole,
    PlaygroundOnboarding,
    TeamSize,
)
from onyx.server.features.playground_trial import lead
from onyx.server.features.playground_trial.models import SalesLead, SalesLeadKind
from onyx.server.features.suggested_questions.models import UseCase
from onyx.server.models import TrialDates

ADMIN = User(id=uuid4(), email="sam@acme.com", is_active=True)
NOW = datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)
ENDS = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)


def _record(**fields: Any) -> PlaygroundOnboarding:
    return PlaygroundOnboarding.model_validate(
        {
            "owner_user_id": ADMIN.id,
            "role": OnboardingRole.HEAD_OF_IT_ENGINEERING_OR_KNOWLEDGE,
            "team_size": TeamSize.ELEVEN_TO_FIFTY,
            "use_case": UseCase.HR,
            "industry": "computer software",
            "company": CompanyInfo(company_name="Acme"),
            **fields,
        }
    )


def _workspace(
    monkeypatch: pytest.MonkeyPatch,
    record: PlaygroundOnboarding | None,
    trial_end: datetime | None = ENDS,
) -> None:
    monkeypatch.setattr(lead, "load_onboarding", lambda: record)
    monkeypatch.setattr(lead, "trial_dates", lambda: TrialDates(end=trial_end))
    monkeypatch.setattr(lead, "get_total_filtered_users_count", lambda *_, **__: 3)
    monkeypatch.setattr(lead, "get_invited_users", lambda: ["a@acme.com"])
    monkeypatch.setattr(lead, "count_connectors", lambda _: 2)
    monkeypatch.setattr(lead, "count_documents", lambda _: 418)
    monkeypatch.setattr(lead, "count_workspace_messages", lambda _: 57)


def _build(
    kind: SalesLeadKind = SalesLeadKind.EMAIL, message: str | None = "Hi"
) -> SalesLead:
    return lead.build_sales_lead(
        MagicMock(),
        user=ADMIN,
        kind=kind,
        message=message,
        source="caps-notice",
        now=NOW,
    )


def test_builds_the_lead_from_the_workspace(monkeypatch: pytest.MonkeyPatch) -> None:
    _workspace(monkeypatch, _record())

    built = _build()

    assert built.company == "Acme"
    assert built.answers == {
        "Role": "head of it engineering or knowledge",
        "Team size": "eleven to fifty",
        "Use case": "hr",
        "Industry": "computer software",
    }
    assert built.days_left == 12
    assert (built.active_users, built.invited_users) == (3, 1)
    assert (built.sources, built.documents, built.messages) == (2, 418, 57)


def test_a_company_the_creator_rejected_falls_back_to_the_domain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _workspace(monkeypatch, _record(company_confirmed=False))

    assert _build().company == "acme.com"


def test_a_workspace_without_onboarding_still_sends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _workspace(monkeypatch, None, trial_end=None)

    built = _build()

    assert built.company == "acme.com"
    assert set(built.answers.values()) == {lead.NOT_ANSWERED}
    assert built.days_left is None


def test_renders_every_fact_and_escapes_the_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _workspace(monkeypatch, _record(company=CompanyInfo(company_name="<Acme & Co>")))
    built = _build(message='<script>alert("x")</script>\nSecond line')

    rendered = lead.render_sales_lead(built)
    subject, text, html = rendered.subject, rendered.text, rendered.html

    assert subject == "Playground lead: <Acme & Co> asked for an email reply"
    assert "<script>" in text
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "&lt;Acme &amp; Co&gt;" in html
    assert "<br>Second line" in html
    assert "Onyx Playground" in html
    assert "None" not in html
    for label in ("Who", "Company", "Role", "Opened from", "Trial", "Users"):
        assert f"{label}:" in text
    assert "12 days left, ends 2026-12-21" in text
    assert "3 active, 1 invited" in text


def test_a_booked_call_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    _workspace(monkeypatch, _record())

    rendered = lead.render_sales_lead(_build(SalesLeadKind.CALL, None))

    assert rendered.subject == "Playground lead: Acme booked a call"
    assert "(no message)" in rendered.text


def test_sends_to_sales_with_replies_to_the_admin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _workspace(monkeypatch, _record())
    sent = MagicMock()
    monkeypatch.setattr(lead, "send_rendered_email", sent)
    monkeypatch.setattr(lead, "PLAYGROUND_SALES_EMAIL", "sales@onyx.app")

    lead.send_sales_lead(_build())

    recipient, rendered = sent.call_args.args
    assert recipient == "sales@onyx.app"
    assert sent.call_args.kwargs["reply_to"] == "sam@acme.com"
    assert rendered.images == onyx_branding().images()
