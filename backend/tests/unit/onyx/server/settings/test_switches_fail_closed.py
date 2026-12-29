"""The browser and memory stay off when the settings cannot be read:
`Settings()` defaults both switches to True."""

from collections.abc import Callable
from datetime import timedelta

import pytest
from pydantic import ValidationError

from onyx.server.settings import store
from onyx.server.settings.models import Settings
from onyx.server.settings.store import (
    load_browser_enabled,
    load_hosted_page_retention,
    load_memory_enabled,
)

SWITCHES: list[tuple[str, Callable[[], bool]]] = [
    ("browser_enabled", load_browser_enabled),
    ("memory_enabled", load_memory_enabled),
]


@pytest.mark.parametrize(("_field", "load"), SWITCHES)
def test_off_when_settings_cannot_be_loaded(
    monkeypatch: pytest.MonkeyPatch, _field: str, load: Callable[[], bool]
) -> None:
    def load_settings(raise_on_error: bool = False) -> Settings:
        if raise_on_error:
            raise RuntimeError("kv down")
        return Settings()

    monkeypatch.setattr(store, "load_settings", load_settings)
    assert load() is False


@pytest.mark.parametrize("stored", [True, False])
@pytest.mark.parametrize(("field", "load"), SWITCHES)
def test_follows_stored_setting(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    load: Callable[[], bool],
    stored: bool,
) -> None:
    settings = Settings.model_validate({field: stored})
    monkeypatch.setattr(
        store,
        "load_settings",
        lambda raise_on_error=False: settings,  # noqa: ARG005
    )
    assert load() is stored


def test_chrome_is_off_until_an_admin_turns_it_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        store,
        "load_settings",
        lambda raise_on_error=False: Settings(),  # noqa: ARG005
    )
    assert load_browser_enabled() is True
    assert load_browser_enabled(chrome=True) is False


def test_no_page_retention_while_pages_are_off_or_settings_cannot_be_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def load_settings(raise_on_error: bool = False) -> Settings:
        if raise_on_error:
            raise RuntimeError("kv down")
        return Settings()

    monkeypatch.setattr(store, "load_settings", load_settings)
    assert load_hosted_page_retention() is None

    monkeypatch.setattr(
        store,
        "load_settings",
        lambda raise_on_error=False: Settings(hosted_page_retention_days=30),  # noqa: ARG005
    )
    assert load_hosted_page_retention() is None


def test_page_retention_is_the_stored_period_while_pages_are_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        store,
        "load_settings",
        lambda raise_on_error=False: Settings(hosted_pages_enabled=True),  # noqa: ARG005
    )
    assert load_hosted_page_retention() == timedelta(days=90)


def test_page_retention_is_longer_than_the_warning_week() -> None:
    with pytest.raises(ValidationError):
        Settings(hosted_page_retention_days=7)
