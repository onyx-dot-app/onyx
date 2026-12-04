from collections.abc import Generator
from typing import Literal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.enums import LLMModelFlowType, ModelRole
from onyx.db.llm import (
    fetch_role_model,
    set_role_model,
    upsert_decision_provider,
    upsert_llm_provider,
)
from onyx.db.models import LLMProvider, ModelConfiguration
from onyx.db.voice import (
    delete_voice_provider,
    fetch_zoom_credential_provider,
    upsert_voice_provider,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.manage.llm.api import _validate_zoom_decision_connection
from onyx.server.manage.llm.models import (
    DecisionProviderUpsertRequest,
    LLMProviderUpsertRequest,
    ModelConfigurationUpsertRequest,
)
from onyx.server.manage.voice.api import upsert_voice_provider_endpoint
from onyx.server.manage.voice.models import VoiceProviderUpsertRequest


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


def test_shared_zoom_setup_rotation_and_deletion(transaction: Session) -> None:
    name = f"zoom-shared-{uuid4().hex}"
    voice = upsert_voice_provider(
        db_session=transaction,
        provider_id=None,
        name=name,
        provider_type="zoom",
        api_key="first-key",
        api_key_changed=True,
        api_secret="first-secret",
        api_secret_changed=True,
        stt_model="scribe-live",
        link_decision_provider=True,
    )
    # One zoom_ai provider holds the credentials, Scribe and the decision models.
    provider_id = voice.provider.id
    assert voice.provider.provider == "zoom_ai"
    assert voice.stt_model == "scribe-live"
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
    assert not voice.is_default_stt and not voice.is_default_tts
    upsert_voice_provider(
        db_session=transaction,
        provider_id=provider_id,
        name=name,
        provider_type="zoom",
        api_key="rotated-key",
        api_key_changed=True,
        api_secret="rotated-secret",
        api_secret_changed=True,
        stt_model="scribe-live",
    )
    transaction.expire_all()
    assert (
        len(
            transaction.scalars(
                select(LLMProvider).where(LLMProvider.name == name)
            ).all()
        )
        == 1
    )
    assert _decision_model_names(transaction, provider_id) == {
        "zoom-decisions",
        "zoom-decisions-pro",
    }
    saved = fetch_zoom_credential_provider(transaction, provider_id)
    assert (
        saved is not None and saved.api_key is not None and saved.api_secret is not None
    )
    assert saved.api_key.get_value(apply_mask=False) == "rotated-key"
    assert saved.api_secret.get_value(apply_mask=False) == "rotated-secret"
    delete_voice_provider(transaction, provider_id)
    transaction.expire_all()
    assert transaction.get(LLMProvider, provider_id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["voice", "decision"])
async def test_only_decision_setup_adds_zoom_decisions(
    transaction: Session, mode: Literal["voice", "decision"]
) -> None:
    with (
        patch(
            "onyx.voice.providers.zoom.ZoomVoiceProvider.validate_credentials",
            new_callable=AsyncMock,
        ) as scribe,
        patch(
            "onyx.server.manage.voice.api._validate_decision_credentials",
            new_callable=AsyncMock,
        ) as decisions,
        patch("onyx.server.manage.voice.api.invalidate_provider_listing_cache"),
    ):
        saved = await upsert_voice_provider_endpoint(
            VoiceProviderUpsertRequest(
                name=f"zoom-{mode}-{uuid4().hex}",
                provider_type="zoom",
                validation_mode=mode,
                api_key="key",
                api_secret="secret",
            ),
            MagicMock(),
            transaction,
        )
    assert scribe.await_count == int(mode == "voice")
    assert decisions.await_count == int(mode == "decision")
    assert not saved.is_default_stt and not saved.is_default_tts
    assert bool(_decision_model_names(transaction, saved.id)) is (mode == "decision")


@pytest.mark.asyncio
async def test_failed_decision_validation_rolls_back_the_provider(
    transaction: Session,
) -> None:
    name = f"zoom-failure-{uuid4().hex}"
    with patch(
        "onyx.server.manage.voice.api._validate_decision_credentials",
        new_callable=AsyncMock,
        side_effect=RuntimeError("failure"),
    ):
        with pytest.raises(OnyxError, match="Connection test failed"):
            await upsert_voice_provider_endpoint(
                VoiceProviderUpsertRequest(
                    name=name,
                    provider_type="zoom",
                    validation_mode="decision",
                    api_key="key",
                    api_secret="secret",
                ),
                MagicMock(),
                transaction,
            )
    assert (
        transaction.scalar(select(LLMProvider.id).where(LLMProvider.name == name))
        is None
    )


def test_zoom_link_validation_rejects_relink_and_duplicate_link(
    transaction: Session,
) -> None:
    connections = [
        upsert_voice_provider(
            db_session=transaction,
            provider_id=None,
            name=f"zoom-relink-{uuid4().hex}",
            provider_type="zoom",
            api_key="key",
            api_key_changed=True,
            api_secret="secret",
            api_secret_changed=True,
            link_decision_provider=True,
        ).provider
        for _ in range(2)
    ]
    # A Zoom provider without credentials, as a decision provider not yet linked.
    unlinked = LLMProvider(
        name=f"zoom-unlinked-{uuid4().hex}",
        provider="zoom_ai",
        is_public=True,
        is_auto_mode=False,
    )
    # Holds a key but no secret, so it is no usable connection.
    keyless_secret = LLMProvider(
        name=f"zoom-no-secret-{uuid4().hex}",
        provider="zoom_ai",
        is_public=True,
        is_auto_mode=False,
    )
    keyless_secret.api_key = "key"  # ty: ignore[invalid-assignment]
    transaction.add_all([unlinked, keyless_secret])
    transaction.flush()

    def validate(connection_id: int | None, existing: LLMProvider | None) -> None:
        _validate_zoom_decision_connection(
            provider="zoom_ai",
            zoom_voice_provider_id=connection_id,
            existing_provider=existing,
            api_key=None,
            api_base=None,
            custom_config=None,
            user=MagicMock(),
            db_session=transaction,
        )

    with patch("onyx.server.manage.llm.api.has_global_permission", return_value=True):
        # A Zoom provider is its own connection.
        validate(connections[0].id, connections[0])
        # A new save names the connection it lands on.
        validate(connections[0].id, None)
        for connection_id in (None, connections[1].id):
            with pytest.raises(OnyxError, match="cannot change"):
                validate(connection_id, connections[0])
        with pytest.raises(OnyxError, match="requires a Zoom connection"):
            validate(None, None)
        with pytest.raises(OnyxError, match="requires an API key and secret"):
            validate(keyless_secret.id, None)
        with pytest.raises(OnyxError) as error:
            validate(connections[0].id, unlinked)
    assert error.value.error_code == OnyxErrorCode.CONFLICT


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
