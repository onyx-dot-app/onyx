"""Each llm_provider row serves one section of AI Providers: chat, decision or
voice. Saves never mix the sections' capabilities on one row."""

from collections.abc import Generator
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.enums import LLMProviderPurpose, ModelRole
from onyx.db.llm import (
    fetch_role_model,
    remove_llm_provider,
    set_role_model,
    upsert_decision_provider,
    upsert_llm_provider,
)
from onyx.db.models import LLMProvider, ModelConfiguration
from onyx.error_handling.exceptions import OnyxError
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


def _flows_by_name(session: Session, provider_id: int) -> dict[str, set[str]]:
    models = session.scalars(
        select(ModelConfiguration).where(
            ModelConfiguration.llm_provider_id == provider_id
        )
    ).all()
    return {
        model.name: {flow.value for flow in model.llm_model_flow_types}
        for model in models
    }


def test_decision_save_never_edits_a_chat_provider(transaction: Session) -> None:
    name = "test/dual"
    chat = upsert_llm_provider(
        LLMProviderUpsertRequest(
            name=f"decision-scope-{uuid4().hex}",
            provider="openrouter",
            api_key="test-key",
            model_configurations=[
                ModelConfigurationUpsertRequest(name=name, is_visible=True)
            ],
        ),
        transaction,
    )
    assert chat.purpose == LLMProviderPurpose.CHAT
    set_role_model(transaction, ModelRole.CHAT, chat.id, name)

    with pytest.raises(ValueError, match="not a decision provider"):
        upsert_decision_provider(
            DecisionProviderUpsertRequest(
                id=chat.id,
                provider="openrouter",
                api_key="test-key",
                selected_model_names=[name],
            ),
            transaction,
            discovered_models={name: True},
        )
    transaction.expire_all()
    assert _flows_by_name(transaction, chat.id) == {name: {"chat"}}
    default = fetch_role_model(transaction, ModelRole.CHAT)
    assert default is not None and default.llm_provider_id == chat.id


def test_decision_provider_is_its_own_row(transaction: Session) -> None:
    name = "test/dual"
    decision = upsert_decision_provider(
        DecisionProviderUpsertRequest(
            name=f"decision-unset-{uuid4().hex}",
            provider="openrouter",
            api_key="test-key",
            selected_model_names=[name],
        ),
        transaction,
        discovered_models={name: True},
    )
    assert decision.purpose == LLMProviderPurpose.DECISION
    # A chat-capable decision model carries only the decision capability.
    assert _flows_by_name(transaction, decision.id) == {name: {"decision"}}
    model = transaction.scalar(
        select(ModelConfiguration).where(
            ModelConfiguration.llm_provider_id == decision.id
        )
    )
    # A decision row's selected models are visible.
    assert model is not None and model.is_visible is True

    # Deselecting hides the model; its row and capability stay, as on
    # every other row.
    upsert_decision_provider(
        DecisionProviderUpsertRequest(
            id=decision.id,
            provider="openrouter",
            api_key="test-key",
            selected_model_names=[],
        ),
        transaction,
    )
    transaction.expire_all()
    assert _flows_by_name(transaction, decision.id) == {name: {"decision"}}
    model = transaction.scalar(
        select(ModelConfiguration).where(
            ModelConfiguration.llm_provider_id == decision.id
        )
    )
    assert model is not None and model.is_visible is False

    with pytest.raises(OnyxError, match="decision provider API"):
        upsert_llm_provider(
            LLMProviderUpsertRequest(
                id=decision.id, provider="openrouter", model_configurations=[]
            ),
            transaction,
        )


def test_zoom_decisions_and_scribe_are_separate_rows(transaction: Session) -> None:
    decisions = upsert_decision_provider(
        DecisionProviderUpsertRequest(
            name=f"zoom-decisions-{uuid4().hex}",
            provider="zoom_ai",
            api_key="decision-key",
            api_secret="decision-secret",
            api_secret_changed=True,
            selected_model_names=["zoom-decisions", "zoom-decisions-pro"],
        ),
        transaction,
    )
    scribe = upsert_llm_provider(
        LLMProviderUpsertRequest(
            name=f"zoom-scribe-{uuid4().hex}",
            provider="zoom_ai",
            api_key="voice-key",
            api_secret="voice-secret",
            model_configurations=[
                ModelConfigurationUpsertRequest(
                    name="scribe-live", is_visible=True, supports_stt=True
                )
            ],
        ),
        transaction,
    )
    assert decisions.purpose == LLMProviderPurpose.DECISION
    assert scribe.purpose == LLMProviderPurpose.VOICE
    assert _flows_by_name(transaction, decisions.id) == {
        "zoom-decisions": {"decision"},
        "zoom-decisions-pro": {"decision"},
    }
    assert _flows_by_name(transaction, scribe.id) == {"scribe-live": {"stt"}}

    upsert_decision_provider(
        DecisionProviderUpsertRequest(
            id=decisions.id,
            provider="zoom_ai",
            api_key="rotated-key",
            api_secret="rotated-secret",
            api_secret_changed=True,
            selected_model_names=["zoom-decisions"],
        ),
        transaction,
    )
    transaction.expire_all()
    # The deselected model stays, hidden.
    assert _flows_by_name(transaction, decisions.id) == {
        "zoom-decisions": {"decision"},
        "zoom-decisions-pro": {"decision"},
    }
    saved_scribe = transaction.get(LLMProvider, scribe.id)
    assert saved_scribe is not None and saved_scribe.api_key is not None
    assert saved_scribe.api_key.get_value(apply_mask=False) == "voice-key"

    # Deleting the decision row keeps Zoom Scribe.
    remove_llm_provider(transaction, decisions.id)
    transaction.expire_all()
    assert transaction.get(LLMProvider, decisions.id) is None
    assert transaction.get(LLMProvider, scribe.id) is not None


def test_openai_provider_holds_chat_decision_and_voice_models(
    transaction: Session,
) -> None:
    """A new OpenAI provider is one row with all of OpenAI's model kinds."""
    provider = upsert_llm_provider(
        LLMProviderUpsertRequest(
            name=f"openai-{uuid4().hex}",
            provider="openai",
            model_configurations=[
                ModelConfigurationUpsertRequest(name="gpt-6-luna", is_visible=True),
                ModelConfigurationUpsertRequest(name="whisper-1", is_visible=True),
                ModelConfigurationUpsertRequest(name="tts-1", is_visible=True),
            ],
        ),
        transaction,
    )
    assert provider.purpose == LLMProviderPurpose.CHAT
    # A catalog model has the catalog's capabilities.
    assert _flows_by_name(transaction, provider.id) == {
        "gpt-6-luna": {"chat", "decision", "reasoning", "vision"},
        "whisper-1": {"stt"},
        "tts-1": {"tts"},
    }


def test_voice_save_holds_only_voice_models(transaction: Session) -> None:
    voice = upsert_llm_provider(
        LLMProviderUpsertRequest(
            name=f"openai-voice-{uuid4().hex}",
            provider="openai",
            purpose=LLMProviderPurpose.VOICE,
            is_auto_mode=True,
            model_configurations=[
                ModelConfigurationUpsertRequest(name="whisper-1", is_visible=True),
                ModelConfigurationUpsertRequest(name="tts-1", is_visible=True),
            ],
        ),
        transaction,
    )
    assert voice.purpose == LLMProviderPurpose.VOICE
    assert voice.is_auto_mode is False
    assert _flows_by_name(transaction, voice.id) == {
        "whisper-1": {"stt"},
        "tts-1": {"tts"},
    }
    with pytest.raises(OnyxError, match="not a speech-to-text"):
        upsert_llm_provider(
            LLMProviderUpsertRequest(
                id=voice.id,
                provider="openai",
                model_configurations=[
                    ModelConfigurationUpsertRequest(name="gpt-6-luna", is_visible=True)
                ],
            ),
            transaction,
        )
    with pytest.raises(OnyxError, match="cannot change"):
        upsert_llm_provider(
            LLMProviderUpsertRequest(
                id=voice.id,
                provider="openai",
                purpose=LLMProviderPurpose.CHAT,
                model_configurations=[],
            ),
            transaction,
        )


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


def test_merged_openai_save_keeps_catalog_decision_models(
    transaction: Session,
) -> None:
    """The OpenAI row holds every capability its type offers, so a catalog
    decision model keeps DECISION beside CHAT."""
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
    assert provider.model_configurations[0].supports_decisions is True
    assert provider.model_configurations[0].supports_chat is True
