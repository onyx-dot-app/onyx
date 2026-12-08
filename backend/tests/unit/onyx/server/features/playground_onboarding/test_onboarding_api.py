from collections.abc import Callable
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.playground_onboarding import api
from onyx.server.features.playground_onboarding.models import (
    ChecklistStatus,
    ChecklistSteps,
    CompanyInfo,
    OnboardingUpdate,
    PlaygroundOnboarding,
)

CREATOR = User(id=uuid4(), email="sam@acme.com", is_active=True)


def _record(**fields: object) -> PlaygroundOnboarding:
    return PlaygroundOnboarding.model_validate({"owner_user_id": CREATOR.id, **fields})


def test_lookup_asks_the_control_plane_once(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []
    saved: list[CompanyInfo | None] = []
    acme = CompanyInfo(company_name="Acme")

    def ask(email: str) -> CompanyInfo:
        asked.append(email)
        return acme

    def once(lookup: Callable[[], CompanyInfo | None]) -> PlaygroundOnboarding:
        company = lookup()
        saved.append(company)
        return _record(company=company, lookup_done=True)

    monkeypatch.setattr(api, "load_onboarding", lambda: _record())
    monkeypatch.setattr(api, "_lookup_company", ask)
    monkeypatch.setattr(api, "lookup_company_once", once)

    record = api.lookup_company(CREATOR)

    assert asked == ["sam@acme.com"]
    assert saved == [acme]
    assert record.company == acme


def test_lookup_returns_the_stored_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    done = _record(lookup_done=True)
    monkeypatch.setattr(api, "load_onboarding", lambda: done)
    monkeypatch.setattr(
        api, "_lookup_company", lambda _email: pytest.fail("asked again")
    )

    assert api.lookup_company(CREATOR) == done


def test_lookup_without_onboarding_is_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(api, "load_onboarding", lambda: None)

    with pytest.raises(OnyxError):
        api.lookup_company(CREATOR)


def test_only_the_creator_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    other_admin = User(id=uuid4(), email="lee@acme.com", is_active=True)
    monkeypatch.setattr(api, "load_onboarding", lambda: _record())
    monkeypatch.setattr(
        api, "update_onboarding", lambda _update: pytest.fail("stored an answer")
    )

    with pytest.raises(OnyxError) as error:
        api.patch_onboarding(OnboardingUpdate(), other_admin)

    assert error.value.error_code == OnyxErrorCode.UNAUTHORIZED


def test_only_the_creator_gets_the_checklist(monkeypatch: pytest.MonkeyPatch) -> None:
    other_admin = User(id=uuid4(), email="lee@acme.com", is_active=True)
    monkeypatch.setattr(api, "load_onboarding", lambda: _record())
    monkeypatch.setattr(
        api, "checklist_status", lambda *_args: pytest.fail("read the steps")
    )

    with pytest.raises(OnyxError) as error:
        api.get_checklist(other_admin, MagicMock())

    assert error.value.error_code == OnyxErrorCode.UNAUTHORIZED


def test_the_checklist_reads_the_creators_steps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_session = MagicMock()
    status = ChecklistStatus(
        steps=ChecklistSteps(
            source=True,
            question=False,
            file=False,
            agent=False,
            scheduled_task=False,
            invite=False,
        ),
        sandbox_available=True,
        still_indexing=False,
    )
    asked: list[tuple[object, object]] = []

    def steps(session: object, owner: object) -> ChecklistStatus:
        asked.append((session, owner))
        return status

    monkeypatch.setattr(api, "load_onboarding", lambda: _record())
    monkeypatch.setattr(api, "checklist_status", steps)

    assert api.get_checklist(CREATOR, db_session) == status
    assert asked == [(db_session, CREATOR.id)]
