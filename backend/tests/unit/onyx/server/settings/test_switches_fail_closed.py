"""The browser, memory, hosted pages and their data requests stay off when
the settings cannot be read: `Settings()` defaults these switches to True."""

from collections.abc import Callable
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from onyx.key_value_store.interface import KvKeyNotFoundError
from onyx.server.settings import store
from onyx.server.settings.models import Settings
from onyx.server.settings.store import (
    load_browser_enabled,
    load_hosted_pages_enabled,
    load_memory_enabled,
    load_page_data_requests_enabled,
)

PAGE_SWITCHES: list[tuple[str, Callable[[], bool]]] = [
    ("hosted_pages_enabled", load_hosted_pages_enabled),
    ("hosted_page_data_requests_enabled", load_page_data_requests_enabled),
]
SWITCHES: list[tuple[str, Callable[[], bool]]] = [
    ("browser_enabled", load_browser_enabled),
    ("memory_enabled", load_memory_enabled),
    *PAGE_SWITCHES,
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


def _use_stored_settings(
    monkeypatch: pytest.MonkeyPatch, stored: dict[str, object] | None
) -> None:
    """The settings record as the store holds it. None: no record yet."""
    kv_store = MagicMock()
    if stored is None:
        kv_store.load.side_effect = KvKeyNotFoundError()
    else:
        kv_store.load.return_value = stored
    cache = MagicMock()
    cache.get.return_value = None
    monkeypatch.setattr(store, "get_kv_store", lambda: kv_store)
    monkeypatch.setattr(store, "get_cache_backend", lambda: cache)


# A record that an admin saved before the switches existed holds no value
# for them.
@pytest.mark.parametrize("stored", [None, {"company_name": "Example team"}])
@pytest.mark.parametrize(("_field", "load"), PAGE_SWITCHES)
def test_page_switch_is_on_until_an_admin_turns_it_off(
    monkeypatch: pytest.MonkeyPatch,
    _field: str,
    load: Callable[[], bool],
    stored: dict[str, object] | None,
) -> None:
    _use_stored_settings(monkeypatch, stored)
    assert load() is True


@pytest.mark.parametrize(("field", "load"), PAGE_SWITCHES)
def test_page_switch_that_an_admin_turned_off_stays_off(
    monkeypatch: pytest.MonkeyPatch, field: str, load: Callable[[], bool]
) -> None:
    _use_stored_settings(monkeypatch, {"company_name": "Example team", field: False})
    assert load() is False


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


def test_page_retention_is_longer_than_the_warning_week() -> None:
    with pytest.raises(ValidationError):
        Settings(hosted_page_retention_days=7)
