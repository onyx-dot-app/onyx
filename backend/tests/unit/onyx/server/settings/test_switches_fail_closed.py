"""The browser, memory and past-chat search stay off when the settings cannot
be read: `Settings()` defaults each switch to True."""

from collections.abc import Callable

import pytest

from onyx.server.settings import store
from onyx.server.settings.models import Settings
from onyx.server.settings.store import (
    load_browser_enabled,
    load_memory_enabled,
    load_search_past_chats_enabled,
)

SWITCHES: list[tuple[str, Callable[[], bool]]] = [
    ("browser_enabled", load_browser_enabled),
    ("memory_enabled", load_memory_enabled),
    ("search_past_chats_enabled", load_search_past_chats_enabled),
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
