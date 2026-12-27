from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from onyx.db.enums import SupportedLanguage
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server import playground
from onyx.server.settings import api as settings_api
from onyx.server.settings.models import (
    Settings,
    Tier,
)


@contextmanager
def _noop_lock(*_a: Any, **_k: Any) -> Iterator[None]:
    yield


def _patch_settings(
    payload: dict[str, Any],
    existing: Settings,
    monkeypatch: pytest.MonkeyPatch,
    *,
    ee: bool = False,
    tier: Tier = Tier.COMMUNITY,
    db_session: Any = None,
) -> Settings:
    stored: list[Settings] = []
    monkeypatch.setattr(
        settings_api,
        "load_settings",
        lambda raise_on_error=False: existing,  # noqa: ARG005
    )
    monkeypatch.setattr(settings_api, "store_settings", stored.append)
    monkeypatch.setattr(settings_api, "emit_audit_event", lambda *_a, **_k: None)
    monkeypatch.setattr(settings_api, "settings_write_lock", _noop_lock)
    monkeypatch.setattr(settings_api.global_version, "is_ee_version", lambda: ee)
    if ee:
        import ee.onyx.utils.tier as tier_module

        monkeypatch.setattr(tier_module, "get_tier", lambda: tier)
    settings_api.admin_patch_settings(
        Settings.model_validate(payload),
        current_user=MagicMock(),
        db_session=db_session or MagicMock(),
    )
    assert len(stored) == 1
    return stored[0]


def test_omitted_field_preserved_generally(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Partial merge applies to every field: a write that omits an
    access-control field leaves it unchanged instead of resetting it."""
    existing = Settings(invite_only_enabled=True, maximum_chat_retention_days=30)
    result = _patch_settings({"browser_enabled": False}, existing, monkeypatch)
    assert result.invite_only_enabled is True
    assert result.maximum_chat_retention_days == 30


@pytest.mark.parametrize("sent_tier", ["enterprise", "business"])
def test_sent_tier_is_not_stored(
    monkeypatch: pytest.MonkeyPatch, sent_tier: str
) -> None:
    """The web sends back the whole settings object, tier included."""
    result = _patch_settings(
        {"tier": sent_tier, "company_name": "x"}, Settings(), monkeypatch
    )
    assert result.tier is Tier.COMMUNITY
    assert result.company_name == "x"


def test_response_carries_the_resolved_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stored settings hold no tier, so the response takes the resolved one."""
    import ee.onyx.utils.tier as tier_module

    monkeypatch.setattr(
        settings_api,
        "load_settings",
        lambda raise_on_error=False: Settings(),  # noqa: ARG005
    )
    monkeypatch.setattr(settings_api, "store_settings", lambda _settings: None)
    monkeypatch.setattr(settings_api, "emit_audit_event", lambda *_a, **_k: None)
    monkeypatch.setattr(settings_api, "settings_write_lock", _noop_lock)
    monkeypatch.setattr(settings_api.global_version, "is_ee_version", lambda: True)
    monkeypatch.setattr(tier_module, "get_tier", lambda: Tier.ENTERPRISE)

    response = settings_api.admin_patch_settings(
        Settings.model_validate({"company_name": "x"}),
        current_user=MagicMock(),
        db_session=MagicMock(),
    )

    assert response.tier is Tier.ENTERPRISE


def test_omitted_llm_gateway_enabled_is_preserved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A disabled gateway must not flip back on when an admin patches an
    unrelated field."""
    existing = Settings(llm_gateway_enabled=False)
    result = _patch_settings({"company_name": "x"}, existing, monkeypatch)
    assert result.llm_gateway_enabled is False


def test_llm_gateway_enabled_rejected_below_enterprise_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(OnyxError) as exc_info:
        _patch_settings({"llm_gateway_enabled": False}, Settings(), monkeypatch)
    assert exc_info.value.error_code == OnyxErrorCode.FEATURE_NOT_AVAILABLE


def test_llm_gateway_enabled_updates_on_enterprise_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _patch_settings(
        {"llm_gateway_enabled": False},
        Settings(),
        monkeypatch,
        ee=True,
        tier=Tier.ENTERPRISE,
    )
    assert result.llm_gateway_enabled is False


def test_routing_target_must_be_a_router(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "onyx.db.llm.fetch_model_configuration_by_id",
        lambda *_a, **_k: MagicMock(is_router=False),
    )
    with pytest.raises(OnyxError) as exc_info:
        _patch_settings(
            {"model_routing_model_configuration_id": 3},
            Settings(),
            monkeypatch,
        )
    assert exc_info.value.error_code == OnyxErrorCode.INVALID_INPUT


def test_routing_target_marks_hidden_router_visible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marked: list[MagicMock] = []
    invalidated: list[bool] = []
    monkeypatch.setattr(
        "onyx.db.llm.fetch_model_configuration_by_id",
        lambda *_a, **_k: MagicMock(is_router=True),
    )
    monkeypatch.setattr(
        settings_api,
        "mark_model_configuration_enabled",
        lambda _s, mc: marked.append(mc) or True,
    )
    monkeypatch.setattr(
        settings_api,
        "invalidate_provider_listing_cache",
        lambda: invalidated.append(True),
    )
    result = _patch_settings(
        {"model_routing_model_configuration_id": 3},
        Settings(),
        monkeypatch,
    )
    assert result.model_routing_model_configuration_id == 3
    assert len(marked) == 1
    assert invalidated == [True]


def test_default_language_updates_and_is_preserved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _patch_settings({"default_language": "fr"}, Settings(), monkeypatch)
    assert result.default_language == SupportedLanguage.FR

    # A patch to an unrelated field keeps the workspace language.
    preserved = _patch_settings({"company_name": "x"}, result, monkeypatch)
    assert preserved.default_language == SupportedLanguage.FR


def test_unsupported_default_language_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate({"default_language": "xx"})


def test_playground_refuses_anonymous_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(playground, "IS_PLAYGROUND", True)
    with pytest.raises(OnyxError) as exc_info:
        _patch_settings(
            {"anonymous_user_enabled": True},
            Settings(anonymous_user_enabled=False),
            monkeypatch,
        )
    assert exc_info.value.error_code == OnyxErrorCode.PLAYGROUND_RESTRICTED


def test_playground_refuses_the_llm_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(playground, "IS_PLAYGROUND", True)
    with pytest.raises(OnyxError) as exc_info:
        _patch_settings(
            {"llm_gateway_enabled": True},
            Settings(llm_gateway_enabled=False),
            monkeypatch,
            ee=True,
            tier=Tier.ENTERPRISE,
        )
    assert exc_info.value.error_code == OnyxErrorCode.PLAYGROUND_RESTRICTED


def test_playground_refuses_the_llm_gateway_before_the_tier_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On a Community-tier playground the playground check answers, not the
    tier gate."""
    monkeypatch.setattr(playground, "IS_PLAYGROUND", True)
    with pytest.raises(OnyxError) as exc_info:
        _patch_settings(
            {"llm_gateway_enabled": True},
            Settings(llm_gateway_enabled=False),
            monkeypatch,
            ee=True,
            tier=Tier.COMMUNITY,
        )
    assert exc_info.value.error_code == OnyxErrorCode.PLAYGROUND_RESTRICTED


def test_playground_keeps_other_settings_writable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(playground, "IS_PLAYGROUND", True)
    existing = Settings(anonymous_user_enabled=False, llm_gateway_enabled=False)
    result = _patch_settings({"company_name": "x"}, existing, monkeypatch)
    assert result.company_name == "x"
    assert result.anonymous_user_enabled is False
    assert result.llm_gateway_enabled is False


def test_cloud_still_turns_anonymous_access_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(playground, "IS_PLAYGROUND", False)
    result = _patch_settings(
        {"anonymous_user_enabled": True},
        Settings(anonymous_user_enabled=False),
        monkeypatch,
    )
    assert result.anonymous_user_enabled is True
