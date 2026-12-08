"""Migration a4c7e1f93b20: is_visible becomes is_enabled, every model an
image_generation_config linked is enabled and has the IMAGE_GENERATION flow,
the legacy "Image Gen - …" providers are listed with the other providers and
get deployment_serves_images, so a legacy Azure image model still goes to its
deployment, the default image model stays, and the table is gone."""

from collections.abc import Generator
from uuid import uuid4

import pytest
from sqlalchemy import Connection, Engine, create_engine, select, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from onyx.configs.app_configs import (
    POSTGRES_DB,
    POSTGRES_HOST,
    POSTGRES_PASSWORD,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string
from onyx.db.llm import fetch_existing_llm_providers
from onyx.db.models import LLMProvider, ModelConfiguration
from onyx.image_gen.generation import image_deployment_name
from tests.integration.common_utils.reset import downgrade_postgres, upgrade_postgres

PREVIOUS_REVISION = "3d8f2a6c9b41"


@pytest.fixture
def suffix() -> str:
    return uuid4().hex[:8]


@pytest.fixture
def engine(suffix: str) -> Generator[Engine, None, None]:
    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
    engine = create_engine(
        build_connection_string(
            db=POSTGRES_DB,
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
            host=POSTGRES_HOST,
            port=POSTGRES_PORT,
            db_api=SYNC_DB_API,
        ),
        poolclass=NullPool,
    )
    # The seeded model takes the image default; give it back afterwards.
    with engine.connect() as conn:
        saved_default = conn.execute(
            text(
                "SELECT model_configuration_id FROM model_role "
                "WHERE role = 'IMAGE_GENERATION'"
            )
        ).scalar_one_or_none()
    try:
        downgrade_postgres(
            database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
        )
        yield engine
    finally:
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM llm_provider WHERE name LIKE :pattern"),
                {"pattern": f"%-{suffix}"},
            )
            conn.execute(text("DELETE FROM model_role WHERE role = 'IMAGE_GENERATION'"))
            if saved_default is not None:
                conn.execute(
                    text(
                        "INSERT INTO model_role (role, model_configuration_id) "
                        "VALUES ('IMAGE_GENERATION', :model_id)"
                    ),
                    {"model_id": saved_default},
                )
        engine.dispose()


def _insert_provider(
    conn: Connection,
    name: str,
    provider: str,
    *,
    api_base: str | None = None,
    api_version: str | None = None,
    deployment_name: str | None = None,
) -> int:
    return conn.execute(
        text(
            "INSERT INTO llm_provider (name, provider, is_public, is_auto_mode, "
            "api_base, api_version, deployment_name) VALUES (:name, :provider, "
            "true, false, :api_base, :api_version, :deployment_name) RETURNING id"
        ),
        {
            "name": name,
            "provider": provider,
            "api_base": api_base,
            "api_version": api_version,
            "deployment_name": deployment_name,
        },
    ).scalar_one()


def _insert_model(
    conn: Connection,
    provider_id: int,
    name: str,
    *,
    is_visible: bool,
    flows: tuple[str, ...],
) -> int:
    model_id = conn.execute(
        text(
            "INSERT INTO model_configuration (llm_provider_id, name, is_visible) "
            "VALUES (:provider_id, :name, :is_visible) RETURNING id"
        ),
        {"provider_id": provider_id, "name": name, "is_visible": is_visible},
    ).scalar_one()
    for flow in flows:
        conn.execute(
            text(
                "INSERT INTO llm_model_flow (llm_model_flow_type, "
                "model_configuration_id) VALUES (:flow, :model_id)"
            ),
            {"flow": flow, "model_id": model_id},
        )
    return model_id


def _insert_config(
    conn: Connection, image_provider_id: str, model_id: int, *, owned: bool
) -> None:
    conn.execute(
        text(
            "INSERT INTO image_generation_config (image_provider_id, "
            "model_configuration_id, llm_provider_owned) VALUES (:id, "
            ":model_id, :owned)"
        ),
        {"id": image_provider_id, "model_id": model_id, "owned": owned},
    )


def test_linked_image_models_become_selected_rows(engine: Engine, suffix: str) -> None:
    with engine.begin() as conn:
        # A legacy config with its own OpenAI key.
        legacy_openai_id = _insert_provider(
            conn, f"Image Gen - openai-{suffix}", "openai"
        )
        legacy_openai_model = _insert_model(
            conn,
            legacy_openai_id,
            "gpt-image-1",
            is_visible=True,
            flows=("IMAGE_GENERATION",),
        )
        _insert_config(conn, f"openai-{suffix}", legacy_openai_model, owned=True)

        # A legacy Azure config, whose deployment differs from the model name.
        legacy_azure_id = _insert_provider(
            conn,
            f"Image Gen - azure-{suffix}",
            "azure",
            api_base="https://example.openai.azure.com",
            api_version="2025-04-01-preview",
            deployment_name="image-deployment",
        )
        legacy_azure_model = _insert_model(
            conn, legacy_azure_id, "gpt-image-1", is_visible=True, flows=()
        )
        _insert_config(conn, f"azure-{suffix}", legacy_azure_model, owned=True)

        # A hidden model linked on an admin's provider, which is the default.
        # Its deployment serves its chat model, not the image model.
        provider_id = _insert_provider(
            conn, f"openai-{suffix}", "openai", deployment_name="chat-deployment"
        )
        _insert_model(conn, provider_id, "gpt-6-luna", is_visible=True, flows=("CHAT",))
        linked_model = _insert_model(
            conn, provider_id, "gpt-image-1.5", is_visible=False, flows=()
        )
        _insert_config(conn, f"llm-{provider_id}-{suffix}", linked_model, owned=False)
        conn.execute(
            text(
                "INSERT INTO model_role (role, model_configuration_id) "
                "VALUES ('IMAGE_GENERATION', :model_id) "
                "ON CONFLICT (role) DO UPDATE "
                "SET model_configuration_id = EXCLUDED.model_configuration_id"
            ),
            {"model_id": linked_model},
        )

    upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")

    image_models = [legacy_openai_model, legacy_azure_model, linked_model]
    with engine.connect() as conn:
        assert (
            conn.execute(text("SELECT to_regclass('image_generation_config')"))
        ).scalar_one() is None
        assert (
            conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = current_schema() "
                    "AND table_name = 'model_configuration' "
                    "AND column_name IN ('is_visible', 'is_enabled')"
                )
            )
            .scalars()
            .all()
        ) == ["is_enabled"]

        enabled = dict(
            conn.execute(
                text(
                    "SELECT id, is_enabled FROM model_configuration "
                    "WHERE id = ANY(:ids)"
                ),
                {"ids": image_models},
            )
            .tuples()
            .all()
        )
        assert enabled == dict.fromkeys(image_models, True)

        with_flow = set(
            conn.execute(
                text(
                    "SELECT model_configuration_id FROM llm_model_flow "
                    "WHERE llm_model_flow_type = 'IMAGE_GENERATION' "
                    "AND model_configuration_id = ANY(:ids)"
                ),
                {"ids": image_models},
            ).scalars()
        )
        assert with_flow == set(image_models)

        assert (
            conn.execute(
                text(
                    "SELECT model_configuration_id FROM model_role "
                    "WHERE role = 'IMAGE_GENERATION'"
                )
            ).scalar_one()
            == linked_model
        )

    with Session(engine) as db_session:
        listed_ids = {
            provider.id
            for provider in fetch_existing_llm_providers(
                db_session, flow_type_filter=[]
            )
        }
        assert {legacy_openai_id, legacy_azure_id, provider_id} <= listed_ids

        serves_images = dict(
            db_session.execute(
                select(LLMProvider.id, LLMProvider.deployment_serves_images).where(
                    LLMProvider.id.in_([legacy_openai_id, legacy_azure_id, provider_id])
                )
            )
            .tuples()
            .all()
        )
        assert serves_images == {
            legacy_openai_id: True,
            legacy_azure_id: True,
            provider_id: False,
        }

        # The legacy Azure model still goes to its deployment; a model linked
        # on a provider whose deployment serves chat goes to the deployment
        # named like the model.
        azure_model = db_session.get(ModelConfiguration, legacy_azure_model)
        assert azure_model is not None
        assert image_deployment_name(azure_model) == "image-deployment"
        linked = db_session.get(ModelConfiguration, linked_model)
        assert linked is not None
        assert image_deployment_name(linked) is None
