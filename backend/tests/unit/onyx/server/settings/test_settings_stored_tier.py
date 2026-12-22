"""The tier is resolved on each read. A stored one never breaks a load, and a
write never stores one."""

from typing import Any
from unittest.mock import MagicMock

import pytest

from onyx.server.settings import store
from onyx.server.settings.models import Settings, Tier


def _use_kv_store(monkeypatch: pytest.MonkeyPatch, stored: Any) -> MagicMock:
    kv_store = MagicMock()
    kv_store.load.return_value = stored
    cache = MagicMock()
    cache.get.return_value = None
    monkeypatch.setattr(store, "get_kv_store", lambda: kv_store)
    monkeypatch.setattr(store, "get_cache_backend", lambda: cache)
    return kv_store


@pytest.mark.parametrize("stored_tier", ["business", "enterprise"])
def test_stored_tier_is_not_read_and_other_fields_load(
    monkeypatch: pytest.MonkeyPatch, stored_tier: str
) -> None:
    _use_kv_store(
        monkeypatch,
        {
            "tier": stored_tier,
            "company_name": "Acme",
            "invite_only_enabled": True,
            "maximum_chat_retention_days": 30,
        },
    )

    settings = store.load_settings(raise_on_error=True)

    assert settings.tier is Tier.COMMUNITY
    assert settings.company_name == "Acme"
    assert settings.invite_only_enabled is True
    assert settings.maximum_chat_retention_days == 30


def test_store_settings_does_not_store_the_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kv_store = _use_kv_store(monkeypatch, None)

    store.store_settings(Settings(tier=Tier.ENTERPRISE, company_name="Acme"))

    stored = kv_store.store.call_args.args[1]
    assert "tier" not in stored
    assert stored["company_name"] == "Acme"
