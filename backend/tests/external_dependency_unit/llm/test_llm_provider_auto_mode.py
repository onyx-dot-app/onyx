"""Tests for LLM provider auto-update.

Auto-update adds models a lab releases and removes models it retires. It
never changes the admin's selection or the global defaults.
"""

from collections.abc import Generator
from typing import cast
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from onyx.background.celery.tasks.llm_model_update import tasks as llm_update_tasks
from onyx.db.engine.sql_engine import SqlEngine
from onyx.db.enums import ModelRole
from onyx.db.llm import (
    clear_role,
    fetch_existing_llm_provider,
    fetch_role_model,
    remove_llm_provider,
    set_role_model,
    sync_auto_mode_models,
)
from onyx.db.models import LLMProvider as LLMProviderModel
from onyx.llm.constants import LlmProviderNames
from onyx.llm.well_known_providers import auto_update_service, llm_provider_options
from onyx.llm.well_known_providers.auto_update_service import (
    reset_seen_catalog,
    sync_auto_update_providers,
)
from onyx.server.manage.llm.api import put_llm_provider
from onyx.server.manage.llm.models import (
    LLMProviderUpsertRequest,
    ModelConfigurationUpsertRequest,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE


def _cleanup_provider(db_session: Session, name: str) -> None:
    provider = fetch_existing_llm_provider(name=name, db_session=db_session)
    if provider:
        reset_seen_catalog(provider.id)
        remove_llm_provider(db_session, provider.id)


# The providers the running test created. The sync below is limited to them.
_created_provider_names: set[str] = set()


@pytest.fixture(autouse=True)
def _sync_only_this_tests_providers() -> Generator[None, None, None]:
    """sync_auto_update_providers processes every auto-mode provider in the
    database. Limit it to the providers this test creates, so a sync never
    changes another test's providers."""
    original = auto_update_service.fetch_auto_mode_providers
    _created_provider_names.clear()
    with patch.object(
        auto_update_service,
        "fetch_auto_mode_providers",
        side_effect=lambda db_session: [
            provider
            for provider in original(db_session)
            if provider.name in _created_provider_names
        ],
    ):
        yield
    _created_provider_names.clear()


def _create_provider(
    db_session: Session,
    name: str,
    provider: str,
    is_auto_mode: bool,
    models: dict[str, bool],
    api_base: str | None = None,
) -> LLMProviderModel:
    _created_provider_names.add(name)
    put_llm_provider(
        llm_provider_upsert_request=LLMProviderUpsertRequest(
            name=name,
            provider=provider,
            api_key="sk-test-key-00000000000000000000000000000000000",
            api_key_changed=True,
            api_base=api_base,
            is_auto_mode=is_auto_mode,
            model_configurations=[
                ModelConfigurationUpsertRequest(name=model, is_enabled=visible)
                for model, visible in models.items()
            ],
        ),
        is_creation=True,
        user=MagicMock(),
        db_session=db_session,
    )
    db_session.expire_all()
    created = fetch_existing_llm_provider(name=name, db_session=db_session)
    assert created is not None
    return created


def _visibility(db_session: Session, name: str) -> dict[str, bool]:
    db_session.expire_all()
    provider = fetch_existing_llm_provider(name=name, db_session=db_session)
    assert provider is not None
    return {mc.name: mc.is_enabled for mc in provider.model_configurations}


@pytest.fixture
def provider_name(db_session: Session) -> Generator[str, None, None]:
    name = f"test-auto-provider-{uuid4().hex[:8]}"
    yield name
    db_session.rollback()
    _cleanup_provider(db_session, name)


_CATALOG_PATH = "onyx.llm.well_known_providers.llm_provider_options.fetch_latest_models_for_provider"
_LISTED_PATH = "onyx.llm.model_catalog.iter_latest_models"


@pytest.fixture(autouse=True)
def _listed_matches_catalog() -> Generator[None, None, None]:
    """The full lab listing mirrors each test's patched chat catalog, which
    keeps these tests off the network."""
    with patch(
        _LISTED_PATH,
        side_effect=lambda provider: (
            llm_provider_options.fetch_latest_models_for_provider(provider)
        ),
    ):
        yield


def _sync_with_catalog(catalog: list[str]) -> dict[str, int]:
    with patch(_CATALOG_PATH, return_value=catalog):
        return sync_auto_update_providers()


def test_sync_applies_releases_and_retirements_after_setup(
    db_session: Session, provider_name: str
) -> None:
    provider = _create_provider(
        db_session,
        provider_name,
        LlmProviderNames.OPENAI,
        is_auto_mode=True,
        models={"gpt-a": True, "gpt-b": False, "gpt-old": True, "my-finetune": True},
    )

    # The first sync only records the catalog the admin set up against.
    _sync_with_catalog(["gpt-a", "gpt-b", "gpt-old", "gpt-unpicked"])
    assert _visibility(db_session, provider_name) == {
        "gpt-a": True,
        "gpt-b": False,
        "gpt-old": True,
        "my-finetune": True,
    }

    catalog = ["gpt-a", "gpt-b", "gpt-unpicked", "gpt-new"]
    results = _sync_with_catalog(catalog)

    assert results[str(provider.id)] == 2
    assert _visibility(db_session, provider_name) == {
        "gpt-a": True,
        "gpt-b": False,
        "gpt-new": True,
        "my-finetune": True,
    }
    assert str(provider.id) not in _sync_with_catalog(catalog)


@pytest.mark.parametrize(
    "role, is_enabled", [(ModelRole.CHAT, True), (ModelRole.CHAT_NAMING, False)]
)
def test_sync_removes_a_retired_default_after_the_default_moves(
    db_session: Session, provider_name: str, role: ModelRole, is_enabled: bool
) -> None:
    provider = _create_provider(
        db_session,
        provider_name,
        LlmProviderNames.OPENAI,
        is_auto_mode=True,
        models={"gpt-a": True, "gpt-old": is_enabled},
    )
    previous = fetch_role_model(db_session, role)
    previous_default = (previous.llm_provider_id, previous.name) if previous else None
    try:
        set_role_model(db_session, role, provider.id, "gpt-old")
        _sync_with_catalog(["gpt-a", "gpt-old"])

        _sync_with_catalog(["gpt-a"])
        assert _visibility(db_session, provider_name) == {
            "gpt-a": True,
            "gpt-old": is_enabled,
        }

        set_role_model(db_session, role, provider.id, "gpt-a")
        _sync_with_catalog(["gpt-a"])
        assert _visibility(db_session, provider_name) == {"gpt-a": True}
    finally:
        if previous_default:
            set_role_model(db_session, role, *previous_default)
        else:
            clear_role(db_session, role)


def test_sync_keeps_retired_models_of_a_custom_endpoint(
    db_session: Session, provider_name: str
) -> None:
    """The lab shut the models down, but the gateway can still serve them. Once
    the provider uses the lab's own endpoint, the sync removes them."""
    provider = _create_provider(
        db_session,
        provider_name,
        LlmProviderNames.OPENAI,
        is_auto_mode=True,
        models={"gpt-a": True, "gpt-old": True, "gpt-off": False},
        api_base="https://example.com/v1",
    )
    _sync_with_catalog(["gpt-a", "gpt-old", "gpt-off"])
    _sync_with_catalog(["gpt-a", "gpt-new"])
    assert _visibility(db_session, provider_name) == {
        "gpt-a": True,
        "gpt-old": True,
        "gpt-off": False,
        "gpt-new": True,
    }

    provider.api_base = None
    db_session.commit()
    _sync_with_catalog(["gpt-a", "gpt-new"])
    assert _visibility(db_session, provider_name) == {"gpt-a": True, "gpt-new": True}


def test_sync_keeps_a_model_that_only_changed_mode(
    db_session: Session, provider_name: str
) -> None:
    """A model that moves from "chat" to "responses" leaves the chat catalog
    but the lab still serves it, so auto-update must not retire it."""
    _create_provider(
        db_session,
        provider_name,
        LlmProviderNames.OPENAI,
        is_auto_mode=True,
        models={"gpt-a": True, "gpt-health": True},
    )
    _sync_with_catalog(["gpt-a", "gpt-health"])

    with patch(_LISTED_PATH, return_value=["gpt-a", "gpt-health"]):
        _sync_with_catalog(["gpt-a"])

    assert _visibility(db_session, provider_name) == {
        "gpt-a": True,
        "gpt-health": True,
    }

    with patch(_LISTED_PATH, return_value=None):
        _sync_with_catalog(["gpt-a"])

    # The reads can disagree: a model in the chat list stays available.
    with patch(_LISTED_PATH, return_value=["gpt-health"]):
        _sync_with_catalog(["gpt-a"])

    assert _visibility(db_session, provider_name) == {
        "gpt-a": True,
        "gpt-health": True,
    }

    with patch(_LISTED_PATH, return_value=["gpt-a"]):
        _sync_with_catalog(["gpt-a"])

    assert _visibility(db_session, provider_name) == {"gpt-a": True}


@pytest.mark.usefixtures("restore_chat_default")
def test_sync_does_not_change_the_global_default(
    db_session: Session, provider_name: str
) -> None:
    provider = _create_provider(
        db_session,
        provider_name,
        LlmProviderNames.OPENAI,
        is_auto_mode=True,
        models={"gpt-a": True, "gpt-old": True},
    )
    set_role_model(
        db_session=db_session,
        role=ModelRole.CHAT,
        provider_id=provider.id,
        model_name="gpt-old",
    )

    sync_auto_mode_models(
        db_session=db_session,
        provider=provider,
        released_model_names=["gpt-new"],
        retired_model_names={"gpt-old"},
    )

    default_model = fetch_role_model(db_session, ModelRole.CHAT)
    assert default_model is not None
    assert default_model.llm_provider_id == provider.id
    assert default_model.name == "gpt-old"
    assert _visibility(db_session, provider_name) == {
        "gpt-a": True,
        "gpt-old": True,
        "gpt-new": True,
    }


def test_turning_auto_update_on_records_a_new_baseline(
    db_session: Session, provider_name: str
) -> None:
    provider = _create_provider(
        db_session,
        provider_name,
        LlmProviderNames.OPENAI,
        is_auto_mode=True,
        models={"gpt-a": True},
    )
    _sync_with_catalog(["gpt-a"])

    for is_auto_mode in (False, True):
        put_llm_provider(
            llm_provider_upsert_request=LLMProviderUpsertRequest(
                id=provider.id,
                name=provider_name,
                provider=LlmProviderNames.OPENAI,
                is_auto_mode=is_auto_mode,
                model_configurations=[
                    ModelConfigurationUpsertRequest(name="gpt-a", is_enabled=True)
                ],
            ),
            is_creation=False,
            user=MagicMock(),
            db_session=db_session,
        )

    # Released while auto-update was off, so the admin has already seen it.
    _sync_with_catalog(["gpt-a", "gpt-while-off"])
    _sync_with_catalog(["gpt-a", "gpt-while-off"])
    assert _visibility(db_session, provider_name) == {"gpt-a": True}


def test_toggling_auto_update_keeps_the_saved_models(
    db_session: Session, provider_name: str
) -> None:
    provider = _create_provider(
        db_session,
        provider_name,
        LlmProviderNames.OPENAI,
        is_auto_mode=False,
        models={"gpt-a": True, "gpt-b": False, "my-finetune": True},
    )

    put_llm_provider(
        llm_provider_upsert_request=LLMProviderUpsertRequest(
            id=provider.id,
            name=provider_name,
            provider=LlmProviderNames.OPENAI,
            is_auto_mode=True,
            model_configurations=[
                ModelConfigurationUpsertRequest(name=mc.name, is_enabled=mc.is_enabled)
                for mc in provider.model_configurations
            ],
        ),
        is_creation=False,
        user=MagicMock(),
        db_session=db_session,
    )

    db_session.expire_all()
    updated = fetch_existing_llm_provider(name=provider_name, db_session=db_session)
    assert updated is not None
    assert updated.is_auto_mode is True
    assert _visibility(db_session, provider_name) == {
        "gpt-a": True,
        "gpt-b": False,
        "my-finetune": True,
    }


def test_auto_update_request_without_models_keeps_the_saved_models(
    db_session: Session, provider_name: str
) -> None:
    provider = _create_provider(
        db_session,
        provider_name,
        LlmProviderNames.OPENAI,
        is_auto_mode=False,
        models={"gpt-a": True, "gpt-b": False},
    )

    put_llm_provider(
        llm_provider_upsert_request=LLMProviderUpsertRequest(
            id=provider.id,
            name=provider_name,
            provider=LlmProviderNames.OPENAI,
            is_auto_mode=True,
            model_configurations=[],
        ),
        is_creation=False,
        user=MagicMock(),
        db_session=db_session,
    )

    assert _visibility(db_session, provider_name) == {"gpt-a": True, "gpt-b": False}


def test_aggregators_do_not_get_auto_update(
    db_session: Session, provider_name: str
) -> None:
    provider = _create_provider(
        db_session,
        provider_name,
        LlmProviderNames.OPENROUTER,
        is_auto_mode=True,
        models={"z-ai/glm-5.3": True},
    )
    assert provider.is_auto_mode is False

    # A provider saved with the flag before auto-update was limited to labs.
    provider.is_auto_mode = True
    db_session.commit()

    _sync_with_catalog(["z-ai/glm-5.3"])
    results = _sync_with_catalog(["other/model"])

    assert str(provider.id) not in results
    assert _visibility(db_session, provider_name) == {"z-ai/glm-5.3": True}


_SERVICE = "onyx.llm.well_known_providers.auto_update_service"


@pytest.fixture
def restore_chat_default(db_session: Session) -> Generator[None, None, None]:
    """Put the tenant's chat default back after a test that changes it:
    set_role_model moves the tenant's chat default."""
    previous = fetch_role_model(db_session, ModelRole.CHAT)
    previous_default = (
        (previous.llm_provider_id, previous.name) if previous is not None else None
    )
    yield
    db_session.rollback()
    if previous_default is not None:
        set_role_model(
            db_session=db_session,
            provider_id=previous_default[0],
            model_name=previous_default[1],
            role=ModelRole.CHAT,
        )


def _sync_on_playground(
    catalog: list[str],
    offered: set[str],
    default: str | None,
    onyx_key: bool = True,
) -> None:
    with (
        patch(f"{_SERVICE}.IS_PLAYGROUND", True),
        patch(f"{_SERVICE}.is_onyx_managed_provider", return_value=onyx_key),
        patch(
            f"{_SERVICE}.is_offered_on_playground",
            side_effect=lambda _provider, name, _rec: name in offered,
        ),
        patch(f"{_SERVICE}.playground_default_model", return_value=default),
    ):
        _sync_with_catalog(catalog)


def test_playground_sync_shows_exactly_the_models_its_price_rule_offers(
    db_session: Session, provider_name: str
) -> None:
    """A model hidden on release appears once the rule offers it, and a model
    that stops qualifying is hidden. The rule is rechecked on every sync."""
    _create_provider(
        db_session,
        provider_name,
        LlmProviderNames.OPENAI,
        is_auto_mode=True,
        models={"gpt-a": True, "gpt-b": True},
    )
    _sync_with_catalog(["gpt-a", "gpt-b"])
    catalog = ["gpt-a", "gpt-b", "gpt-new"]

    # Released before the recommended list includes it: hidden.
    _sync_on_playground(catalog, {"gpt-a", "gpt-b"}, None)
    assert _visibility(db_session, provider_name) == {
        "gpt-a": True,
        "gpt-b": True,
        "gpt-new": False,
    }

    _sync_on_playground(catalog, {"gpt-a", "gpt-new"}, None)
    assert _visibility(db_session, provider_name) == {
        "gpt-a": True,
        "gpt-b": False,
        "gpt-new": True,
    }


@pytest.mark.usefixtures("restore_chat_default")
def test_playground_sync_replaces_a_chat_default_the_rule_no_longer_offers(
    db_session: Session, provider_name: str
) -> None:
    provider = _create_provider(
        db_session,
        provider_name,
        LlmProviderNames.OPENAI,
        is_auto_mode=True,
        models={"gpt-pricey": True, "gpt-cheap": True},
    )
    set_role_model(
        db_session=db_session,
        provider_id=provider.id,
        model_name="gpt-pricey",
        role=ModelRole.CHAT,
    )
    _sync_with_catalog(["gpt-pricey", "gpt-cheap"])

    _sync_on_playground(["gpt-pricey", "gpt-cheap"], {"gpt-cheap"}, "gpt-cheap")

    default_model = fetch_role_model(db_session, ModelRole.CHAT)
    assert default_model is not None
    assert default_model.llm_provider_id == provider.id
    assert default_model.name == "gpt-cheap"
    assert _visibility(db_session, provider_name) == {
        "gpt-pricey": False,
        "gpt-cheap": True,
    }


def test_cloud_sync_does_not_apply_the_playground_rule(
    db_session: Session, provider_name: str
) -> None:
    _create_provider(
        db_session,
        provider_name,
        LlmProviderNames.OPENAI,
        is_auto_mode=True,
        models={"gpt-a": True},
    )
    _sync_with_catalog(["gpt-a"])
    with patch(f"{_SERVICE}.is_offered_on_playground", return_value=False) as offered:
        _sync_with_catalog(["gpt-a", "gpt-new"])

    offered.assert_not_called()
    assert _visibility(db_session, provider_name) == {"gpt-a": True, "gpt-new": True}


@pytest.mark.usefixtures("restore_chat_default")
def test_playground_sync_keeps_a_retired_model_hidden(
    db_session: Session, provider_name: str
) -> None:
    """A retired model the catalog sync keeps, here because it holds the chat
    default, is not shown again by the playground rule, even though the
    recommendations still offer it. The default is replaced first."""
    provider = _create_provider(
        db_session,
        provider_name,
        LlmProviderNames.OPENAI,
        is_auto_mode=True,
        models={"gpt-a": True, "gpt-retired": True},
    )
    set_role_model(
        db_session=db_session,
        provider_id=provider.id,
        model_name="gpt-retired",
        role=ModelRole.CHAT,
    )
    _sync_with_catalog(["gpt-a", "gpt-retired"])

    _sync_on_playground(["gpt-a"], {"gpt-a", "gpt-retired"}, "gpt-a")

    default_model = fetch_role_model(db_session, ModelRole.CHAT)
    assert default_model is not None
    assert default_model.name == "gpt-a"
    assert _visibility(db_session, provider_name) == {
        "gpt-a": True,
        "gpt-retired": False,
    }


@pytest.mark.usefixtures("restore_chat_default")
def test_playground_sync_takes_a_replacement_default_from_another_provider(
    db_session: Session, provider_name: str
) -> None:
    """The default's own provider offers nothing any more, so the replacement
    comes from another provider the rule manages."""
    other_name = f"{provider_name}-other"
    provider = _create_provider(
        db_session,
        provider_name,
        LlmProviderNames.OPENAI,
        is_auto_mode=True,
        models={"gpt-pricey": True},
    )
    other = _create_provider(
        db_session,
        other_name,
        LlmProviderNames.ANTHROPIC,
        is_auto_mode=True,
        models={"claude-cheap": True},
    )
    try:
        set_role_model(
            db_session=db_session,
            provider_id=provider.id,
            model_name="gpt-pricey",
            role=ModelRole.CHAT,
        )
        catalogs = {
            LlmProviderNames.OPENAI: ["gpt-pricey"],
            LlmProviderNames.ANTHROPIC: ["claude-cheap"],
        }
        with patch(_CATALOG_PATH, side_effect=lambda name: catalogs[name]):
            sync_auto_update_providers()
        with (
            patch(_CATALOG_PATH, side_effect=lambda name: catalogs[name]),
            patch(f"{_SERVICE}.IS_PLAYGROUND", True),
            patch(f"{_SERVICE}.is_onyx_managed_provider", return_value=True),
            patch(
                f"{_SERVICE}.is_offered_on_playground",
                side_effect=lambda _provider, name, _rec: name == "claude-cheap",
            ),
            patch(
                f"{_SERVICE}.playground_default_model",
                side_effect=lambda _provider, _rec, candidates: (
                    next(iter(candidates)) if candidates else None
                ),
            ),
        ):
            sync_auto_update_providers()

        default_model = fetch_role_model(db_session, ModelRole.CHAT)
        assert default_model is not None
        assert default_model.llm_provider_id == other.id
        assert default_model.name == "claude-cheap"
        assert _visibility(db_session, provider_name) == {"gpt-pricey": False}
    finally:
        db_session.rollback()
        _cleanup_provider(db_session, other_name)


def _create_provisioned_openrouter(
    db_session: Session, name: str, models: dict[str, bool]
) -> LLMProviderModel:
    """An OpenRouter provider as playground provisioning saves it: in auto
    mode, which the provider API refuses to an aggregator."""
    provider = _create_provider(
        db_session, name, LlmProviderNames.OPENROUTER, is_auto_mode=True, models=models
    )
    provider.is_auto_mode = True
    db_session.commit()
    return provider


def test_playground_sync_applies_the_rule_to_openrouter_without_a_catalog(
    db_session: Session, provider_name: str
) -> None:
    """OpenRouter has no lab catalog, but the playground rule still decides
    which of its saved models show, so a model the rule stops offering is
    hidden instead of failing when it is picked."""
    _create_provisioned_openrouter(
        db_session, provider_name, {"z-ai/glm-cheap": True, "z-ai/glm-pricey": True}
    )

    with (
        patch(_CATALOG_PATH) as catalog_fetch,
        patch(f"{_SERVICE}.IS_PLAYGROUND", True),
        patch(f"{_SERVICE}.is_onyx_managed_provider", return_value=True),
        patch(
            f"{_SERVICE}.is_offered_on_playground",
            side_effect=lambda _provider, name, _rec: name == "z-ai/glm-cheap",
        ),
        patch(f"{_SERVICE}.playground_default_model", return_value=None),
    ):
        sync_auto_update_providers()

    catalog_fetch.assert_not_called()
    assert _visibility(db_session, provider_name) == {
        "z-ai/glm-cheap": True,
        "z-ai/glm-pricey": False,
    }


@pytest.mark.usefixtures("restore_chat_default")
def test_playground_sync_replaces_an_openrouter_chat_default_it_no_longer_offers(
    db_session: Session, provider_name: str
) -> None:
    provider = _create_provisioned_openrouter(
        db_session, provider_name, {"z-ai/glm-cheap": True, "z-ai/glm-pricey": True}
    )
    set_role_model(
        db_session=db_session,
        role=ModelRole.CHAT,
        provider_id=provider.id,
        model_name="z-ai/glm-pricey",
    )

    _sync_on_playground([], {"z-ai/glm-cheap"}, "z-ai/glm-cheap")

    default_model = fetch_role_model(db_session, ModelRole.CHAT)
    assert default_model is not None
    assert default_model.llm_provider_id == provider.id
    assert default_model.name == "z-ai/glm-cheap"


def test_playground_sync_leaves_a_provider_on_the_tenants_own_key_alone(
    db_session: Session, provider_name: str
) -> None:
    _create_provider(
        db_session,
        provider_name,
        LlmProviderNames.OPENAI,
        is_auto_mode=True,
        models={"gpt-a": True, "gpt-pricey": True},
    )
    _sync_with_catalog(["gpt-a", "gpt-pricey"])

    _sync_on_playground(["gpt-a", "gpt-pricey"], {"gpt-a"}, "gpt-a", onyx_key=False)

    assert _visibility(db_session, provider_name) == {
        "gpt-a": True,
        "gpt-pricey": True,
    }


@pytest.mark.usefixtures("restore_chat_default")
def test_playground_sync_replaces_a_chat_default_only_with_a_chat_model(
    db_session: Session, provider_name: str
) -> None:
    """The other provider offers an image model and a chat model. The image
    model cannot be a chat default, so the chat model is chosen and the sync
    does not fail."""
    other_name = f"{provider_name}-other"
    provider = _create_provider(
        db_session,
        provider_name,
        LlmProviderNames.OPENAI,
        is_auto_mode=True,
        models={"gpt-pricey": True},
    )
    other = _create_provider(
        db_session,
        other_name,
        LlmProviderNames.ANTHROPIC,
        is_auto_mode=True,
        models={"a-image-model": True, "claude-cheap": True},
    )
    try:
        image_model = next(
            mc for mc in other.model_configurations if mc.name == "a-image-model"
        )
        for flow in list(image_model.llm_model_flows):
            db_session.delete(flow)
        db_session.commit()
        db_session.expire_all()
        set_role_model(
            db_session=db_session,
            provider_id=provider.id,
            model_name="gpt-pricey",
            role=ModelRole.CHAT,
        )
        catalogs = {
            LlmProviderNames.OPENAI: ["gpt-pricey"],
            LlmProviderNames.ANTHROPIC: ["a-image-model", "claude-cheap"],
        }
        with patch(_CATALOG_PATH, side_effect=lambda name: catalogs[name]):
            sync_auto_update_providers()
        with (
            patch(_CATALOG_PATH, side_effect=lambda name: catalogs[name]),
            patch(f"{_SERVICE}.IS_PLAYGROUND", True),
            patch(f"{_SERVICE}.is_onyx_managed_provider", return_value=True),
            patch(
                f"{_SERVICE}.is_offered_on_playground",
                side_effect=lambda _provider, name, _rec: name != "gpt-pricey",
            ),
            patch(
                f"{_SERVICE}.playground_default_model",
                side_effect=lambda _provider, _rec, candidates: (
                    min(candidates) if candidates else None
                ),
            ),
        ):
            sync_auto_update_providers()

        default_model = fetch_role_model(db_session, ModelRole.CHAT)
        assert default_model is not None
        assert (default_model.llm_provider_id, default_model.name) == (
            other.id,
            "claude-cheap",
        )
    finally:
        db_session.rollback()
        _cleanup_provider(db_session, other_name)


def test_sync_task_holds_no_connection_during_catalog_fetch(
    db_session: Session, provider_name: str
) -> None:
    """The task reads the providers and writes each provider's changes in
    short sessions, so the catalog fetch holds no database connection."""
    _create_provider(
        db_session,
        provider_name,
        LlmProviderNames.OPENAI,
        is_auto_mode=True,
        models={"gpt-a": True},
    )
    db_session.commit()
    pool = cast(QueuePool, SqlEngine.get_engine().pool)
    baseline = pool.checkedout()
    fetches: list[int] = []

    current_catalog: list[str] = []

    def fetch_catalog(_provider: str) -> list[str]:
        fetches.append(pool.checkedout() - baseline)
        return list(current_catalog)

    with (
        patch(_CATALOG_PATH, side_effect=fetch_catalog),
        patch.object(
            llm_update_tasks, "AUTO_LLM_CONFIG_URL", "https://example.com/llm.json"
        ),
    ):
        # The first run records the catalog; the second applies the release.
        results = []
        for catalog in (["gpt-a"], ["gpt-a", "gpt-new"]):
            current_catalog[:] = catalog
            results.append(
                llm_update_tasks.check_for_auto_llm_updates.apply(
                    kwargs={"tenant_id": POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE}
                ).get()
            )

    assert results == [True, True]
    assert fetches and all(count == 0 for count in fetches)
    assert _visibility(db_session, provider_name) == {"gpt-a": True, "gpt-new": True}
