from collections.abc import Iterator
from contextlib import contextmanager
from uuid import uuid4

import pytest

from onyx.configs.constants import KV_PLAYGROUND_ONBOARDING_KEY
from onyx.db.models import User
from onyx.error_handling.exceptions import OnyxError
from onyx.key_value_store.interface import KvKeyNotFoundError
from onyx.server.features.playground_onboarding import store
from onyx.server.features.playground_onboarding.models import (
    CompanyInfo,
    OnboardingRole,
    OnboardingStep,
    OnboardingUpdate,
    PlaygroundOnboarding,
    TeamSize,
)
from onyx.server.features.suggested_questions import store as suggested_store
from onyx.server.features.suggested_questions.models import UseCase
from onyx.utils.special_types import JSON_ro


class _FakeKvStore:
    def __init__(self) -> None:
        self.data: dict[str, JSON_ro] = {}
        self.writes = 0

    def store(self, key: str, val: JSON_ro) -> None:
        self.data[key] = val
        self.writes += 1

    def load(self, key: str, refresh_cache: bool = False) -> JSON_ro:  # noqa: ARG002
        if key not in self.data:
            raise KvKeyNotFoundError()
        return self.data[key]


@contextmanager
def _no_lock(**_kwargs: object) -> Iterator[None]:
    yield


@pytest.fixture
def kv(monkeypatch: pytest.MonkeyPatch) -> _FakeKvStore:
    fake = _FakeKvStore()
    monkeypatch.setattr(store, "get_kv_store", lambda: fake)
    monkeypatch.setattr(store, "cache_shared_lock", _no_lock)
    monkeypatch.setattr(store, "get_current_tenant_id", lambda: "tenant")
    return fake


def test_no_record_until_seeded(kv: _FakeKvStore) -> None:
    assert store.load_onboarding() is None
    with pytest.raises(OnyxError):
        store.update_onboarding(OnboardingUpdate(role=OnboardingRole.OTHER))
    assert kv.writes == 0


@pytest.mark.usefixtures("kv")
def test_seed_keeps_an_existing_record() -> None:
    creator = uuid4()
    store.seed_onboarding(creator)
    store.update_onboarding(OnboardingUpdate(team_size=TeamSize.JUST_ME))

    store.seed_onboarding(uuid4())

    record = store.load_onboarding()
    assert record is not None
    assert record.owner_user_id == creator
    assert record.team_size == TeamSize.JUST_ME


def test_update_keeps_fields_it_does_not_set(kv: _FakeKvStore) -> None:
    store.seed_onboarding(uuid4())
    store.update_onboarding(OnboardingUpdate(role=OnboardingRole.OTHER))

    record = store.update_onboarding(
        OnboardingUpdate(use_case=UseCase.SALES, step=OnboardingStep.INDUSTRY)
    )

    assert record is not None
    assert record.role == OnboardingRole.OTHER
    assert record.use_case == UseCase.SALES
    assert record.step == OnboardingStep.INDUSTRY
    assert KV_PLAYGROUND_ONBOARDING_KEY in kv.data


@pytest.mark.usefixtures("kv")
def test_null_keeps_the_stored_value() -> None:
    store.seed_onboarding(uuid4())
    store.update_onboarding(OnboardingUpdate(step=OnboardingStep.SOURCE))

    record = store.update_onboarding(OnboardingUpdate.model_validate({"step": None}))

    assert record.step == OnboardingStep.SOURCE


@pytest.mark.usefixtures("kv")
def test_completing_ends_onboarding() -> None:
    store.seed_onboarding(uuid4())

    record = store.update_onboarding(OnboardingUpdate(step=OnboardingStep.DONE))

    assert record is not None
    assert record.step == OnboardingStep.DONE
    assert record.completed_at is not None


def test_company_lookup_runs_once(kv: _FakeKvStore) -> None:
    store.seed_onboarding(uuid4())
    acme = CompanyInfo(company_name="Acme", industry="software")
    asked: list[str] = []

    def lookup() -> CompanyInfo:
        asked.append("asked")
        return acme

    first = store.lookup_company_once(lookup)
    writes = kv.writes
    second = store.lookup_company_once(lookup)

    assert asked == ["asked"]
    assert first.company == acme
    assert second.lookup_done
    assert kv.writes == writes


@pytest.mark.usefixtures("kv")
def test_use_case_comes_from_onboarding() -> None:
    person = User(id=uuid4(), email="kim@acme.com", is_active=True)
    store.seed_onboarding(uuid4())
    assert suggested_store.use_case_for(person) == UseCase.OTHER

    store.update_onboarding(OnboardingUpdate(use_case=UseCase.SUPPORT))

    assert suggested_store.use_case_for(person) == UseCase.SUPPORT


@pytest.mark.usefixtures("kv")
def test_agent_picker_dismissal_is_kept() -> None:
    store.seed_onboarding(uuid4())

    store.update_onboarding(OnboardingUpdate(agent_picker_dismissed=True))
    record = store.update_onboarding(OnboardingUpdate(step=OnboardingStep.DONE))

    assert record.agent_picker_dismissed


def test_a_record_saved_before_the_picker_loads(kv: _FakeKvStore) -> None:
    older = PlaygroundOnboarding(owner_user_id=uuid4())
    kv.data[KV_PLAYGROUND_ONBOARDING_KEY] = older.model_dump(
        mode="json", exclude={"agent_picker_dismissed"}
    )

    record = store.load_onboarding()

    assert record is not None
    assert not record.agent_picker_dismissed
