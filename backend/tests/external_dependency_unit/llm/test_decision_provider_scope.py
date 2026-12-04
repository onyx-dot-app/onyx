from collections.abc import Generator
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.enums import LLMModelFlowType, ModelRole
from onyx.db.llm import (
    fetch_role_model,
    remove_llm_provider,
    set_role_model,
    upsert_decision_provider,
    upsert_llm_provider,
)
from onyx.db.models import LLMProvider, ModelConfiguration
from onyx.server.manage.llm.models import (
    DecisionProviderUpsertRequest,
    LLMProviderUpsertRequest,
    ModelConfigurationUpsertRequest,
)


@pytest.fixture
def transaction(db_session: Session) -> Generator[Session, None, None]:
    with patch.object(db_session, "commit", side_effect=db_session.flush):
        try:
            yield db_session
        finally:
            db_session.rollback()


def test_decision_scope_preserves_shared_chat_model_and_default(
    transaction: Session,
) -> None:
    name = "test/dual"
    provider = upsert_llm_provider(
        LLMProviderUpsertRequest(
            name=f"decision-scope-{uuid4().hex}",
            provider="openrouter",
            api_key="test-key",
            is_public=False,
            is_auto_mode=True,
            deployment_name="shared-chat-deployment",
            model_configurations=[
                ModelConfigurationUpsertRequest(
                    name=name,
                    is_visible=True,
                    max_input_tokens=7654,
                    custom_display_name="Chat model",
                    temperature_default=0.4,
                    supports_image_input=True,
                )
            ],
        ),
        transaction,
    )
    set_role_model(transaction, ModelRole.CHAT, provider.id, name)
    model = transaction.scalar(
        select(ModelConfiguration).where(
            ModelConfiguration.llm_provider_id == provider.id
        )
    )
    assert model is not None
    model_id = model.id

    upsert_decision_provider(
        DecisionProviderUpsertRequest(
            id=provider.id,
            provider="openrouter",
            api_key="test-key",
            selected_model_names=[name],
        ),
        transaction,
        discovered_models={name: True},
    )
    transaction.expire_all()
    model = transaction.get(ModelConfiguration, model_id)
    assert model is not None
    assert model.is_visible is True
    assert model.max_input_tokens == 7654
    assert model.custom_display_name == "Chat model"
    assert model.temperature_default == 0.4
    assert LLMModelFlowType.VISION in model.llm_model_flow_types

    upsert_decision_provider(
        DecisionProviderUpsertRequest(
            id=provider.id,
            provider="openrouter",
            api_key="test-key",
            selected_model_names=[],
        ),
        transaction,
    )
    transaction.expire_all()
    model = transaction.get(ModelConfiguration, model_id)
    assert model is not None
    assert model.is_visible is True
    assert model.max_input_tokens == 7654
    assert model.custom_display_name == "Chat model"
    assert model.temperature_default == 0.4
    assert set(model.llm_model_flow_types) == {
        LLMModelFlowType.CHAT,
        LLMModelFlowType.VISION,
    }
    default = fetch_role_model(transaction, ModelRole.CHAT)
    assert default is not None and default.id == model_id
    saved = transaction.get(LLMProvider, provider.id)
    assert saved is not None and saved.is_public is False
    assert saved.is_auto_mode is True
    assert saved.deployment_name == "shared-chat-deployment"


def test_provider_setup_does_not_enable_chat(
    transaction: Session,
) -> None:
    provider = upsert_decision_provider(
        DecisionProviderUpsertRequest(
            name=f"decision-unset-{uuid4().hex}",
            provider="openrouter",
            api_key="test-key",
            selected_model_names=["test/dual"],
        ),
        transaction,
        discovered_models={"test/dual": True},
    )
    model = transaction.scalar(
        select(ModelConfiguration).where(
            ModelConfiguration.llm_provider_id == provider.id
        )
    )
    assert model is not None and model.is_visible is False
    assert set(model.llm_model_flow_types) == {
        LLMModelFlowType.CHAT,
        LLMModelFlowType.DECISION,
    }


def _decision_model_names(session: Session, provider_id: int) -> set[str]:
    models = session.scalars(
        select(ModelConfiguration).where(
            ModelConfiguration.llm_provider_id == provider_id
        )
    ).all()
    return {
        model.name
        for model in models
        if LLMModelFlowType.DECISION in model.llm_model_flow_types
    }


def _zoom_request(
    name: str,
    provider_id: int | None,
    api_key: str,
    api_secret: str,
    decision_models: set[str],
) -> LLMProviderUpsertRequest:
    return LLMProviderUpsertRequest(
        id=provider_id,
        name=name,
        provider="zoom_ai",
        api_key=api_key,
        api_secret=api_secret,
        model_configurations=[
            ModelConfigurationUpsertRequest(
                name=decision_name,
                is_visible=False,
                supports_decisions=decision_name in decision_models,
            )
            for decision_name in ("zoom-decisions", "zoom-decisions-pro")
        ]
        + [
            ModelConfigurationUpsertRequest(
                name="scribe-live", is_visible=True, supports_stt=True
            )
        ],
    )


def test_shared_zoom_setup_rotation_and_deletion(transaction: Session) -> None:
    name = f"zoom-shared-{uuid4().hex}"
    view = upsert_llm_provider(
        _zoom_request(
            name,
            None,
            "first-key",
            "first-secret",
            {"zoom-decisions", "zoom-decisions-pro"},
        ),
        transaction,
    )
    # One zoom_ai provider holds the credentials, Scribe and the decision models.
    provider_id = view.id
    models = {
        model.name: model
        for model in transaction.scalars(
            select(ModelConfiguration).where(
                ModelConfiguration.llm_provider_id == provider_id
            )
        ).all()
    }
    assert set(models) == {"scribe-live", "zoom-decisions", "zoom-decisions-pro"}
    assert models["scribe-live"].is_visible
    assert models["scribe-live"].llm_model_flow_types == [LLMModelFlowType.STT]
    for decision_name in ("zoom-decisions", "zoom-decisions-pro"):
        assert not models[decision_name].is_visible
        assert models[decision_name].llm_model_flow_types == [LLMModelFlowType.DECISION]

    upsert_llm_provider(
        _zoom_request(
            name, provider_id, "rotated-key", "rotated-secret", {"zoom-decisions"}
        ),
        transaction,
    )
    transaction.expire_all()
    assert _decision_model_names(transaction, provider_id) == {"zoom-decisions"}
    saved = transaction.get(LLMProvider, provider_id)
    assert (
        saved is not None and saved.api_key is not None and saved.api_secret is not None
    )
    assert saved.api_key.get_value(apply_mask=False) == "rotated-key"
    assert saved.api_secret.get_value(apply_mask=False) == "rotated-secret"
    remove_llm_provider(transaction, provider_id)
    transaction.expire_all()
    assert transaction.get(LLMProvider, provider_id) is None


def test_scope_rejects_unverified_decision_flag(transaction: Session) -> None:
    with pytest.raises(ValueError, match="does not support decisions"):
        upsert_decision_provider(
            DecisionProviderUpsertRequest(
                name=f"invalid-decision-{uuid4().hex}",
                provider="openai",
                selected_model_names=["gpt-6-sol"],
            ),
            transaction,
        )


def test_general_save_does_not_select_catalog_decision_models(
    transaction: Session,
) -> None:
    provider = upsert_llm_provider(
        LLMProviderUpsertRequest(
            provider="openai",
            model_configurations=[
                ModelConfigurationUpsertRequest(
                    name="gpt-6-luna", is_visible=True, supports_decisions=True
                ),
            ],
        ),
        transaction,
    )
    assert provider.model_configurations[0].supports_decisions is False
    assert provider.model_configurations[0].supports_chat is True
