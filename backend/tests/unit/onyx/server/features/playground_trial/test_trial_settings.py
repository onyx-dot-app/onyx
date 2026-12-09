from datetime import datetime, timezone

import pytest

from onyx.server.features.playground_trial import trial_settings


def _deployment(
    monkeypatch: pytest.MonkeyPatch,
    *,
    playground: bool = True,
    cal_link: str = "team/onyx/demo",
    email: str = "sales@onyx.app",
    email_configured: bool = True,
) -> None:
    monkeypatch.setattr(trial_settings, "IS_PLAYGROUND", playground)
    monkeypatch.setattr(trial_settings, "PLAYGROUND_SALES_CAL_LINK", cal_link)
    monkeypatch.setattr(trial_settings, "PLAYGROUND_SALES_EMAIL", email)
    monkeypatch.setattr(trial_settings, "EMAIL_CONFIGURED", email_configured)


def test_the_playground_offers_both(monkeypatch: pytest.MonkeyPatch) -> None:
    _deployment(monkeypatch)

    assert trial_settings.sales_cal_link() == "team/onyx/demo"
    assert trial_settings.sales_email_enabled() is True


def test_off_the_playground_neither_is_offered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _deployment(monkeypatch, playground=False)

    assert trial_settings.sales_cal_link() is None
    assert trial_settings.sales_email_enabled() is False


def test_an_empty_link_hides_the_call(monkeypatch: pytest.MonkeyPatch) -> None:
    _deployment(monkeypatch, cal_link="")

    assert trial_settings.sales_cal_link() is None


@pytest.mark.parametrize(
    ("email", "email_configured"), [("", True), ("sales@onyx.app", False)]
)
def test_the_email_needs_an_address_and_a_sender(
    monkeypatch: pytest.MonkeyPatch, email: str, email_configured: bool
) -> None:
    _deployment(monkeypatch, email=email, email_configured=email_configured)

    assert trial_settings.sales_email_enabled() is False


def test_the_trial_end_is_the_tenants(monkeypatch: pytest.MonkeyPatch) -> None:
    ends = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
    asked: list[str] = []

    def read(tenant_id: str) -> datetime | None:
        asked.append(tenant_id)
        return ends

    _deployment(monkeypatch)
    monkeypatch.setattr(trial_settings, "get_current_tenant_id", lambda: "tenant_abc")
    monkeypatch.setattr(trial_settings, "tenant_trial_end_fn", read)

    assert trial_settings.trial_end() == ends
    assert asked == ["tenant_abc"]


def test_no_trial_end_off_the_playground(monkeypatch: pytest.MonkeyPatch) -> None:
    _deployment(monkeypatch, playground=False)
    monkeypatch.setattr(trial_settings, "tenant_trial_end_fn", lambda _: None)

    assert trial_settings.trial_end() is None
