import importlib
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from types import ModuleType

import pytest

from onyx.configs import app_configs
from onyx.server.features.playground_trial import trial_settings
from onyx.server.models import TrialDates
from shared_configs import configs

Deploy = Callable[..., ModuleType]


@pytest.fixture
def deploy(monkeypatch: pytest.MonkeyPatch) -> Iterator[Deploy]:
    """The settings module as a deployment with these values would load it."""

    def load(
        *,
        playground: bool = True,
        cal_link: str = "team/onyx/demo",
        email: str = "sales@onyx.app",
        email_configured: bool = True,
    ) -> ModuleType:
        monkeypatch.setattr(configs, "IS_PLAYGROUND", playground)
        monkeypatch.setattr(configs, "PLAYGROUND_SALES_CAL_LINK", cal_link)
        monkeypatch.setattr(configs, "PLAYGROUND_SALES_EMAIL", email)
        monkeypatch.setattr(app_configs, "EMAIL_CONFIGURED", email_configured)
        return importlib.reload(trial_settings)

    yield load
    monkeypatch.undo()
    importlib.reload(trial_settings)


def test_the_playground_offers_both(deploy: Deploy) -> None:
    loaded = deploy()

    assert loaded.SALES_CAL_LINK == "team/onyx/demo"
    assert loaded.SALES_EMAIL_ENABLED is True


def test_off_the_playground_neither_is_offered(deploy: Deploy) -> None:
    loaded = deploy(playground=False)

    assert loaded.SALES_CAL_LINK is None
    assert loaded.SALES_EMAIL_ENABLED is False


def test_an_empty_link_hides_the_call(deploy: Deploy) -> None:
    assert deploy(cal_link="").SALES_CAL_LINK is None


@pytest.mark.parametrize(
    ("email", "email_configured"), [("", True), ("sales@onyx.app", False)]
)
def test_the_email_needs_an_address_and_a_sender(
    deploy: Deploy, email: str, email_configured: bool
) -> None:
    loaded = deploy(email=email, email_configured=email_configured)

    assert loaded.SALES_EMAIL_ENABLED is False


def test_the_trial_dates_are_the_tenants(monkeypatch: pytest.MonkeyPatch) -> None:
    ends = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
    dates = TrialDates(end=ends, delete_at=ends + timedelta(days=7))
    asked: list[str] = []

    def read(tenant_id: str) -> TrialDates:
        asked.append(tenant_id)
        return dates

    monkeypatch.setattr(trial_settings, "IS_PLAYGROUND", True)
    monkeypatch.setattr(trial_settings, "get_current_tenant_id", lambda: "tenant_abc")
    monkeypatch.setattr(trial_settings, "tenant_trial_dates_fn", read)

    assert trial_settings.trial_dates() == dates
    assert asked == ["tenant_abc"]


def test_no_trial_dates_off_the_playground(monkeypatch: pytest.MonkeyPatch) -> None:
    read: list[str] = []
    monkeypatch.setattr(trial_settings, "IS_PLAYGROUND", False)
    monkeypatch.setattr(trial_settings, "tenant_trial_dates_fn", read.append)

    assert trial_settings.trial_dates() == TrialDates()
    assert read == []
