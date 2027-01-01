"""
Tests that deleting an LLM provider, or turning one of its models off, clears
the personal default models (UserPreferences.default_model) that reference it,
so users fall back to the global default instead of a dangling reference.
"""

from uuid import uuid4

from sqlalchemy.orm import Session

from onyx.db.llm import remove_llm_provider, upsert_llm_provider
from onyx.db.user_preferences import (
    fetch_user_preferences,
    upsert_user_preferences__no_commit,
)
from onyx.llm.constants import LlmProviderNames
from onyx.server.manage.llm.models import (
    LLMProviderUpsertRequest,
    LLMProviderView,
    ModelConfigurationUpsertRequest,
)
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user


def _create_test_provider(
    db_session: Session,
    name: str,
    enabled_by_model: dict[str, bool] | None = None,
    provider_id: int | None = None,
) -> LLMProviderView:
    return upsert_llm_provider(
        LLMProviderUpsertRequest(
            id=provider_id,
            name=name,
            provider=LlmProviderNames.OPENAI,
            api_key="sk-test-key-00000000000000000000000000000000000",
            api_key_changed=True,
            model_configurations=[
                ModelConfigurationUpsertRequest(name=model, is_enabled=is_enabled)
                for model, is_enabled in (
                    enabled_by_model or {"gpt-6-luna": True}
                ).items()
            ],
        ),
        db_session=db_session,
    )


def test_remove_llm_provider_clears_matching_user_defaults(
    db_session: Session,
) -> None:
    provider_to_delete = _create_test_provider(
        db_session, f"test-provider-{uuid4().hex[:8]}"
    )
    provider_to_keep = _create_test_provider(
        db_session, f"test-provider-{uuid4().hex[:8]}"
    )

    affected_user = create_test_user(db_session, "default_model_cleared")
    unaffected_user = create_test_user(db_session, "default_model_kept")

    kept_default = f"{provider_to_keep.name}__openai__gpt-6-luna"
    upsert_user_preferences__no_commit(
        db_session,
        affected_user.id,
        default_model=f"{provider_to_delete.name}__openai__gpt-6-luna",
    )
    upsert_user_preferences__no_commit(
        db_session, unaffected_user.id, default_model=kept_default
    )
    db_session.commit()

    try:
        remove_llm_provider(db_session, provider_to_delete.id)

        assert fetch_user_preferences(affected_user, db_session).default_model is None
        assert (
            fetch_user_preferences(unaffected_user, db_session).default_model
            == kept_default
        )
    finally:
        remove_llm_provider(db_session, provider_to_keep.id)
        # Bulk delete to avoid loading the users' relationship graph
        delete_test_user(db_session, affected_user, unaffected_user)
        db_session.commit()


def test_turning_a_model_off_clears_the_user_defaults_that_name_it(
    db_session: Session,
) -> None:
    name = f"test-provider-{uuid4().hex[:8]}"
    provider = _create_test_provider(
        db_session, name, {"gpt-6-luna": True, "gpt-6-sol": True}
    )
    sol_id = next(
        model.id for model in provider.model_configurations if model.name == "gpt-6-sol"
    )

    by_name_user = create_test_user(db_session, "default_off_by_name")
    by_id_user = create_test_user(db_session, "default_off_by_id")
    other_model_user = create_test_user(db_session, "default_stays_on")

    kept_default = f"{name}__openai__gpt-6-luna"
    upsert_user_preferences__no_commit(
        db_session, by_name_user.id, default_model=f"{name}__openai__gpt-6-sol"
    )
    upsert_user_preferences__no_commit(
        db_session,
        by_id_user.id,
        default_model=f"{name}__openai__gpt-6-sol__mc:{sol_id}",
    )
    upsert_user_preferences__no_commit(
        db_session, other_model_user.id, default_model=kept_default
    )
    db_session.commit()

    try:
        _create_test_provider(
            db_session,
            name,
            {"gpt-6-luna": True, "gpt-6-sol": False},
            provider_id=provider.id,
        )

        assert fetch_user_preferences(by_name_user, db_session).default_model is None
        assert fetch_user_preferences(by_id_user, db_session).default_model is None
        assert (
            fetch_user_preferences(other_model_user, db_session).default_model
            == kept_default
        )
    finally:
        remove_llm_provider(db_session, provider.id)
        delete_test_user(db_session, by_name_user, by_id_user, other_model_user)
        db_session.commit()
