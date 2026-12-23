"""The browser and memory stay off when the settings cannot be read:
`Settings()` defaults both switches to True."""

from collections.abc import Callable
from unittest.mock import MagicMock

import pytest

from onyx.server.settings import store
from onyx.server.settings.models import Settings
from onyx.server.settings.store import (
    load_browser_enabled,
    load_memory_enabled,
)
from tests.unit.fakes import FakeCache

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


@pytest.mark.parametrize("old_value", [True, False])
def test_a_stored_blob_with_the_old_library_keys_still_loads(
    monkeypatch: pytest.MonkeyPatch, old_value: bool
) -> None:
    """No stored setting turns the Library on or off: the LIBRARY_ENABLED
    env var does. Settings stored before that keep `library_enabled` or
    `library_coedit_enabled`, which a load ignores."""
    stored = {"library_enabled": old_value, "library_coedit_enabled": old_value}
    kv_store = MagicMock()
    kv_store.load.return_value = stored
    monkeypatch.setattr(store, "get_kv_store", lambda: kv_store)
    monkeypatch.setattr(store, "get_cache_backend", lambda: FakeCache())
    settings = store.load_settings(raise_on_error=True)
    assert "library_enabled" not in settings.model_dump()
    assert "library_coedit_enabled" not in settings.model_dump()
