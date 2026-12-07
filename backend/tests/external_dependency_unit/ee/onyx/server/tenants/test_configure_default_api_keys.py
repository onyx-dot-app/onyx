from collections.abc import Generator
from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from ee.onyx.server.tenants.provisioning import configure_default_api_keys
from onyx.db.engine.sql_engine import SqlEngine
from onyx.db.enums import LLMProviderPurpose, ModelRole
from onyx.db.llm import fetch_role_model, upsert_llm_provider
from onyx.db.models import Base, LLMProvider
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.constants import LlmProviderNames
from onyx.llm.model_catalog import voice_models_for_provider
from onyx.llm.well_known_providers.auto_update_models import (
    LLMProviderRecommendation,
    LLMRecommendations,
)
from onyx.llm.well_known_providers.models import SimpleKnownModel
from onyx.server.manage.llm.models import (
    LLMProviderUpsertRequest,
    ModelConfigurationUpsertRequest,
)
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

_PROVISIONING_MODULE = "ee.onyx.server.tenants.provisioning"


@pytest.fixture
def tenant_engine() -> Generator[Engine, None, None]:
    """A new, empty tenant schema, as a newly provisioned tenant has."""
    engine = SqlEngine.get_engine()
    schema_name = f"default_providers_test_{uuid4().hex}"
    scoped_engine = engine.execution_options(schema_translate_map={None: schema_name})
    with scoped_engine.begin() as connection:
        connection.execute(CreateSchema(schema_name))
        connection.execute(text(f'SET LOCAL search_path TO "{schema_name}", public'))
        Base.metadata.create_all(
            connection,
            tables=[
                Base.metadata.tables[table_name]
                for table_name in (
                    "llm_provider",
                    "model_configuration",
                    "llm_model_flow",
                    "model_role",
                    "image_generation_config",
                    "llm_provider__persona",
                    "llm_provider__user_group",
                    "persona",
                    "embedding_provider",
                    "search_settings",
                    "user_group",
                    "user",
                    "user_preferences",
                )
            ],
        )
    tenant_token = CURRENT_TENANT_ID_CONTEXTVAR.set(schema_name)
    try:
        yield scoped_engine
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(tenant_token)
        with engine.begin() as connection:
            connection.execute(DropSchema(schema_name, cascade=True))


def test_new_tenant_gets_openai_chat_models_and_chat_default(
    tenant_engine: Engine,
) -> None:
    recommendations = LLMRecommendations(
        version="test",
        updated_at=datetime.now(timezone.utc),
        providers={
            LlmProviderNames.OPENAI: LLMProviderRecommendation(
                default_model=SimpleKnownModel(name="gpt-6.2-sol"),
                additional_visible_models=[SimpleKnownModel(name="gpt-6-luna")],
            )
        },
    )
    with (
        patch(f"{_PROVISIONING_MODULE}.IS_PLAYGROUND", False),
        patch(f"{_PROVISIONING_MODULE}.AUTO_PROVISION_DEFAULT_LLM_PROVIDERS", True),
        patch(f"{_PROVISIONING_MODULE}.OPENAI_DEFAULT_API_KEY", "sk-test-default"),
        patch(f"{_PROVISIONING_MODULE}.ANTHROPIC_DEFAULT_API_KEY", None),
        patch(f"{_PROVISIONING_MODULE}.VERTEXAI_DEFAULT_CREDENTIALS", None),
        patch(f"{_PROVISIONING_MODULE}.OPENROUTER_DEFAULT_API_KEY", None),
        patch(f"{_PROVISIONING_MODULE}.COHERE_DEFAULT_API_KEY", None),
        patch(
            f"{_PROVISIONING_MODULE}.get_recommendations",
            return_value=recommendations,
        ),
        Session(tenant_engine) as db_session,
    ):
        configure_default_api_keys(db_session)

    with Session(tenant_engine) as db_session:
        chat_providers = db_session.scalars(
            select(LLMProvider).where(
                LLMProvider.provider == LlmProviderNames.OPENAI,
                LLMProvider.purpose == LLMProviderPurpose.CHAT,
                LLMProvider.name == "OpenAI",
            )
        ).all()
        assert len(chat_providers) == 1
        model_names = {mc.name for mc in chat_providers[0].model_configurations}
        assert model_names
        assert not model_names & {
            voice_model.name
            for voice_model in voice_models_for_provider(LlmProviderNames.OPENAI)
        }

        default_model = recommendations.get_default_model(LlmProviderNames.OPENAI)
        assert default_model is not None
        chat_default = fetch_role_model(db_session, ModelRole.CHAT)
        assert chat_default is not None
        assert chat_default.llm_provider_id == chat_providers[0].id
        assert chat_default.name == default_model.name


@pytest.mark.parametrize(
    ("model_names", "persona_ids", "error", "match"),
    [
        # Validation refuses a voice model on a chat provider.
        (["gpt-6-luna", "whisper-1"], [], OnyxError, "is a voice model"),
        # The database refuses a persona that does not exist.
        (["gpt-6-luna"], [2_000_000_000], ValueError, "Failed to save LLM provider"),
    ],
)
def test_failed_provider_save_rolls_back_only_its_own_writes(
    tenant_engine: Engine,
    model_names: list[str],
    persona_ids: list[int],
    error: type[Exception],
    match: str,
) -> None:
    refused_name = f"refused-{uuid4().hex}"
    kept_name = f"kept-{uuid4().hex}"
    with Session(tenant_engine) as db_session:
        # Work the caller has pending before the save.
        db_session.add(LLMProvider(name=kept_name, provider=LlmProviderNames.OPENAI))
        db_session.flush()
        with pytest.raises(error, match=match):
            upsert_llm_provider(
                LLMProviderUpsertRequest(
                    name=refused_name,
                    provider=LlmProviderNames.OPENAI,
                    api_key="sk-test-refused",
                    api_key_changed=True,
                    model_configurations=[
                        ModelConfigurationUpsertRequest(name=name, is_visible=True)
                        for name in model_names
                    ],
                    personas=persona_ids,
                ),
                db_session,
            )
        # A caller that goes on to save other work commits the same session.
        db_session.commit()

    with Session(tenant_engine) as db_session:
        saved_names = set(
            db_session.scalars(
                select(LLMProvider.name).where(
                    LLMProvider.name.in_([refused_name, kept_name])
                )
            )
        )
        assert saved_names == {kept_name}
