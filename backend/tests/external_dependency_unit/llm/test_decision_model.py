from collections.abc import Generator
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import inspect, text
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
from onyx.db.models import Base, Persona, User
from onyx.error_handling.exceptions import OnyxError
from onyx.server.manage.llm.models import (
    DecisionProviderUpsertRequest,
    DefaultModelRequest,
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
                    # Model rows carry cost overrides.
                    "model_cost_override",
                    "llm_model_flow",
                    "model_role",
                    "llm_provider__persona",
                    "llm_provider__user_group",
                    "persona",
                    "user_group",
                    "user",
                    "user_preferences",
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
    # The deselected model stays hidden; both are decision-only.
    assert {
        model.name: (set(model.llm_model_flow_types), model.is_enabled)
        for model in stored.model_configurations
    } == {
        "jev-latest": ({LLMModelFlowType.DECISION}, False),
        "jev-future": ({LLMModelFlowType.DECISION}, True),
    }

    # The general provider save never edits a decision row.
    with pytest.raises(OnyxError, match="decision provider API"):
        upsert_llm_provider(
            LLMProviderUpsertRequest(
                id=decision_provider.id,
                provider="typesafe",
                keep_existing_models=True,
                model_configurations=[
                    ModelConfigurationUpsertRequest(name="jev-future", is_enabled=False)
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
                ModelConfigurationUpsertRequest(name="instructor-chat", is_enabled=True)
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
                    is_enabled=True,
                    display_name="Team chat",
                )
            ],
        ),
        db_session,
    )
    db_session.expire_all()
    selected = fetch_role_model(db_session, ModelRole.CHAT)
    assert selected is not None
    assert (selected.name, selected.display_name) == (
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


def _azure_request() -> LLMProviderUpsertRequest:
    return LLMProviderUpsertRequest(
        provider="azure",
        deployment_name="production",
        model_configurations=[
            ModelConfigurationUpsertRequest(name="production", is_enabled=True),
            ModelConfigurationUpsertRequest(name="other", is_enabled=False),
        ],
    )


@pytest.mark.parametrize("source", ["default", "candidate", "direct", "retained"])
def test_azure_limit_includes_models_enabled_by_defaults(
    db_session: Session, source: str
) -> None:
    request = _azure_request()
    if source == "default":
        request.default_changes = {
            ModelRole.CHAT: DefaultModelRequest(model_name="other")
        }
    elif source == "candidate":
        request.chat_default_candidate = "other"
    elif source == "retained":
        request.id = upsert_llm_provider(request, db_session).id
        request.keep_existing_models = True
        request.model_configurations = request.model_configurations[1:]
        request.model_configurations[0].is_enabled = True
    else:
        request.model_configurations[1].is_enabled = True
    with pytest.raises(OnyxError, match="one chat model"):
        upsert_llm_provider(request, db_session)


def test_fixed_azure_default_can_only_enable_one_model(db_session: Session) -> None:
    from onyx.server.manage.llm.api import _build_provider_descriptors

    request = _azure_request()
    request.deployment_name = "custom-alias"
    request.chat_default_candidate = "production"
    saved = upsert_llm_provider(request, db_session)
    provider = fetch_existing_llm_provider_by_id(
        saved.id, db_session, include_model_configurations=False
    )
    assert provider is not None
    descriptor = _build_provider_descriptors(db_session, [provider], [])[0]
    assert [m.name for m in descriptor.model_configurations] == ["production"]
    with pytest.raises(OnyxError, match="one chat model"):
        set_role_model(db_session, ModelRole.CHAT, saved.id, "other")


def test_fixed_azure_picker_keeps_search_and_pinned_defaults_bounded(
    db_session: Session,
) -> None:
    from onyx.server.manage.llm.api import (
        _build_provider_descriptors,
        _page_model_windows,
        list_llm_provider_models,
    )

    request = _azure_request()
    request.deployment_name = None
    request.model_configurations[1].is_enabled = True
    request.model_configurations.extend(
        ModelConfigurationUpsertRequest(name=f"alias-{i}", is_enabled=True)
        for i in range(55)
    )
    saved = upsert_llm_provider(request, db_session)
    provider = fetch_existing_llm_provider_by_id(saved.id, db_session)
    assert provider
    provider.deployment_name = "production"
    other = next(m for m in provider.model_configurations if m.name == "other")
    db_session.flush()
    db_session.expire(provider, ["model_configurations"])
    with (
        patch("onyx.server.manage.llm.api.has_global_permission", return_value=False),
        patch("onyx.server.manage.llm.api.fetch_user_group_ids", return_value=set()),
    ):
        page = list_llm_provider_models(
            saved.id, 0, "other", None, None, User(), db_session
        )
    assert not page.model_configurations
    assert "model_configurations" in inspect(provider).unloaded
    admin = _page_model_windows(db_session, [provider], [other])[provider.id]
    assert [m.name for m in admin.model_configurations] == ["production"]
    assert admin.next_offset is None
    descriptor = _build_provider_descriptors(db_session, [provider], [other])[0]
    assert [m.name for m in descriptor.model_configurations] == ["production"]
    assert descriptor.next_model_configuration_offset is None
    assert "model_configurations" in inspect(provider).unloaded


def test_saved_chat_cannot_call_a_conflicting_azure_alias(db_session: Session) -> None:
    from contextlib import nullcontext

    from onyx.llm.factory import get_llm_for_persona
    from onyx.llm.override_models import LLMOverride
    from onyx.server.manage.llm import api

    request = _azure_request()
    request.deployment_name = None
    request.model_configurations[1].is_enabled = True
    saved = upsert_llm_provider(request, db_session)
    provider = fetch_existing_llm_provider_by_id(saved.id, db_session)
    assert provider is not None
    provider.deployment_name = "production"
    db_session.flush()
    persona = Persona(id=1)
    actual = next(m for m in provider.model_configurations if m.name == "production")
    with (
        patch.object(api, "fetch_persona_with_groups", return_value=persona),
        patch.object(api, "has_global_permission", return_value=True),
    ):
        assert api.get_valid_model_names_for_persona(1, User(), db_session) == [
            "production"
        ]
        assert api.get_valid_model_configuration_ids_for_persona(
            persona, User(), db_session
        ) == {actual.id}
    with (
        patch(
            "onyx.llm.factory.get_session_with_current_tenant",
            return_value=nullcontext(db_session),
        ),
        patch("onyx.llm.factory.fetch_user_group_ids", return_value=set()),
        patch("onyx.llm.factory.has_global_permission", return_value=True),
        patch("onyx.llm.factory.llm_from_provider") as build,
    ):
        for model in provider.model_configurations:
            override = LLMOverride(model_configuration_id=model.id)
            if model.name == "production":
                get_llm_for_persona(Persona(id=1), User(), None, override)
            else:
                with pytest.raises(OnyxError, match="Azure deployment"):
                    get_llm_for_persona(Persona(id=1), User(), None, override)
        build.assert_called_once()
