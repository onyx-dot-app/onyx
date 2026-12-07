from collections.abc import Generator
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from onyx.db.engine.sql_engine import SqlEngine
from onyx.db.enums import LLMModelFlowType, ModelRole
from onyx.db.llm import (
    fetch_existing_llm_provider_by_id,
    fetch_model_configurations_page,
    fetch_role_model,
    set_role_model,
    sync_model_configurations,
    upsert_decision_provider,
    upsert_llm_provider,
)
from onyx.db.models import Base
from onyx.error_handling.exceptions import OnyxError
from onyx.server.manage.llm.models import (
    DecisionProviderUpsertRequest,
    LLMProviderUpsertRequest,
    LLMProviderView,
    ModelConfigurationUpsertRequest,
    SyncModelEntry,
)
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR


@pytest.fixture
def db_session() -> Generator[Session, None, None]:
    SqlEngine.init_engine(pool_size=10, max_overflow=5)
    engine = SqlEngine.get_engine()
    schema_name = f"decision_model_test_{uuid4().hex}"
    scoped_engine = engine.execution_options(schema_translate_map={None: schema_name})
    with scoped_engine.begin() as connection:
        connection.execute(CreateSchema(schema_name))
        connection.execute(text(f'SET LOCAL search_path TO "{schema_name}", public'))
        Base.metadata.create_all(
            connection,
            tables=[
                Base.metadata.tables[name]
                for name in (
                    "llm_provider",
                    "model_configuration",
                    # A decision save keeps a deselected model with an override.
                    "model_cost_override",
                    "llm_model_flow",
                    "model_role",
                    "image_generation_config",
                    "llm_provider__persona",
                    "llm_provider__user_group",
                    "persona",
                    "user_group",
                    "user",
                    "user_preferences",
                    # Provider saves check the Contextual Retrieval model.
                    "embedding_provider",
                    "search_settings",
                )
            ],
        )
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(schema_name)
    try:
        with Session(scoped_engine) as session:
            yield session
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)
        with engine.begin() as connection:
            connection.execute(DropSchema(schema_name, cascade=True))


@pytest.fixture
def decision_provider(db_session: Session) -> LLMProviderView:
    return upsert_decision_provider(
        DecisionProviderUpsertRequest(
            name="TypeSafe decisions",
            provider="typesafe",
            selected_model_names=["jev-latest"],
        ),
        db_session,
    )


def test_decision_row_takes_models_only_from_the_decision_save(
    db_session: Session, decision_provider: LLMProviderView
) -> None:
    discovered = SyncModelEntry(
        name="jev-future",
        display_name="Jev Future",
        supports_chat=False,
        supports_decisions=True,
    )
    # Discovery never writes to a decision row.
    assert (
        sync_model_configurations(db_session, decision_provider.id, [discovered]) == 0
    )
    stored = fetch_existing_llm_provider_by_id(decision_provider.id, db_session)
    assert stored is not None
    assert {model.name for model in stored.model_configurations} == {"jev-latest"}

    upsert_decision_provider(
        DecisionProviderUpsertRequest(
            id=decision_provider.id,
            provider="typesafe",
            selected_model_names=["jev-future"],
        ),
        db_session,
        discovered_models={"jev-latest": False, "jev-future": False},
    )
    db_session.expire_all()
    stored = fetch_existing_llm_provider_by_id(decision_provider.id, db_session)
    assert stored is not None
    # The deselected model is removed; the selected one is decision-only.
    assert {
        model.name: set(model.llm_model_flow_types)
        for model in stored.model_configurations
    } == {"jev-future": {LLMModelFlowType.DECISION}}

    # The general provider save never edits a decision row.
    with pytest.raises(OnyxError, match="decision provider API"):
        upsert_llm_provider(
            LLMProviderUpsertRequest(
                id=decision_provider.id,
                provider="typesafe",
                keep_existing_models=True,
                model_configurations=[
                    ModelConfigurationUpsertRequest(name="jev-future", is_visible=False)
                ],
            ),
            db_session,
        )


def test_decision_model_cannot_become_contextual_rag_model(
    db_session: Session, decision_provider: LLMProviderView
) -> None:
    from onyx.server.manage.search_settings import validate_contextual_rag_model

    model_id = decision_provider.model_configurations[0].id
    with pytest.raises(OnyxError, match="requires a chat model"):
        validate_contextual_rag_model(model_id, db_session, True)


def test_custom_chat_model_can_be_created_and_edited_as_default(
    db_session: Session,
) -> None:
    provider = upsert_llm_provider(
        LLMProviderUpsertRequest(
            name="Local chat",
            provider="ollama",
            model_configurations=[
                ModelConfigurationUpsertRequest(name="instructor-chat", is_visible=True)
            ],
        ),
        db_session,
    )
    set_role_model(db_session, ModelRole.CHAT, provider.id, "instructor-chat")
    upsert_llm_provider(
        LLMProviderUpsertRequest(
            id=provider.id,
            provider="ollama",
            model_configurations=[
                ModelConfigurationUpsertRequest(
                    name="instructor-chat",
                    is_visible=True,
                    custom_display_name="Team chat",
                )
            ],
        ),
        db_session,
    )
    db_session.expire_all()
    selected = fetch_role_model(db_session, ModelRole.CHAT)
    assert selected is not None
    assert (selected.name, selected.custom_display_name) == (
        "instructor-chat",
        "Team chat",
    )


def test_chat_row_takes_a_discovered_model_only_once_it_serves_chat(
    db_session: Session,
) -> None:
    provider = upsert_llm_provider(
        LLMProviderUpsertRequest(
            name="Router", provider="openrouter", model_configurations=[]
        ),
        db_session,
    )
    sync_model_configurations(
        db_session,
        provider.id,
        [
            SyncModelEntry(
                name="vendor/dual",
                display_name="Dual",
                supports_chat=False,
                supports_decisions=True,
            )
        ],
    )
    db_session.expire_all()
    first = fetch_existing_llm_provider_by_id(provider.id, db_session)
    assert first is not None
    assert all(model.name != "vendor/dual" for model in first.model_configurations)
    sync_model_configurations(
        db_session,
        provider.id,
        [
            SyncModelEntry(
                name="vendor/dual",
                display_name="Dual",
                supports_chat=True,
                supports_decisions=True,
            )
        ],
    )
    db_session.expire_all()
    stored = fetch_existing_llm_provider_by_id(provider.id, db_session)
    assert stored is not None
    assert set(stored.model_configurations[0].llm_model_flow_types) == {
        LLMModelFlowType.CHAT,
    }


def test_chat_pagination_filters_before_ranking_and_keeps_admin_catalog(
    db_session: Session,
) -> None:
    from onyx.server.manage.llm.api import _page_model_windows

    provider = upsert_llm_provider(
        LLMProviderUpsertRequest(
            name="Router", provider="openrouter", model_configurations=[]
        ),
        db_session,
    )
    sync_model_configurations(
        db_session,
        provider.id,
        [
            SyncModelEntry(
                name=f"a-nonchat-{index:03}",
                display_name=f"Non-chat {index}",
                supports_chat=False,
            )
            for index in range(60)
        ]
        + [
            SyncModelEntry(name=f"z-chat-{index:03}", display_name=f"Chat {index}")
            for index in range(55)
        ],
    )
    first = fetch_model_configurations_page(
        db_session, [provider.id], flow_type=LLMModelFlowType.CHAT
    )[provider.id]
    assert [model.name for model in first.model_configurations] == [
        f"z-chat-{index:03}" for index in range(50)
    ]
    assert first.next_offset == 50
    second = fetch_model_configurations_page(
        db_session, [provider.id], offset=50, flow_type=LLMModelFlowType.CHAT
    )[provider.id]
    assert [model.name for model in second.model_configurations] == [
        f"z-chat-{index:03}" for index in range(50, 55)
    ]
    assert second.next_offset is None
    admin_page = fetch_model_configurations_page(db_session, [provider.id])[provider.id]
    assert [model.name for model in admin_page.model_configurations] == [
        f"a-nonchat-{index:03}" for index in range(50)
    ]
    assert admin_page.next_offset == 50
    search_page = fetch_model_configurations_page(
        db_session, [provider.id], name_query="054", flow_type=LLMModelFlowType.CHAT
    )[provider.id]
    assert [model.name for model in search_page.model_configurations] == ["z-chat-054"]
    assert search_page.next_offset is None
    stored = fetch_existing_llm_provider_by_id(provider.id, db_session)
    assert stored is not None
    pinned = _page_model_windows(
        db_session,
        [stored],
        [search_page.model_configurations[0], admin_page.model_configurations[0]],
        flow_type=LLMModelFlowType.CHAT,
    )[provider.id]
    assert [model.name for model in pinned.model_configurations] == [
        *[f"z-chat-{index:03}" for index in range(50)],
        "z-chat-054",
    ]
    assert pinned.next_offset == 50
