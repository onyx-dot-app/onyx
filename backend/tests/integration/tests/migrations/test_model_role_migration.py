"""Migration 609429379ca0: the `is_default` flags on `llm_model_flow` and
`image_generation_config` become rows of `model_role`, and the job flow rows
(CHAT_NAMING, SEARCH_SELECTION, CRAFT, CONTEXTUAL_RAG) are deleted. The flags
stay for the previous release, which reads them during the deploy."""

from collections.abc import Generator
from uuid import uuid4

import pytest
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.orm import Session

from onyx.configs.app_configs import (
    POSTGRES_DB,
    POSTGRES_HOST,
    POSTGRES_PASSWORD,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string
from onyx.db.image_generation import create_image_generation_config__no_commit
from tests.integration.common_utils.reset import downgrade_postgres, upgrade_postgres

PREVIOUS_REVISION = "5b34675f100f"
# The last revision before d26d57de2b06 drops the kept flags.
KEPT_FLAGS_REVISION = "6f3e2a9c1b7d"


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
        )
    )
    # The test replaces the deployment's defaults; put them back afterwards.
    with engine.connect() as conn:
        saved_roles = (
            conn.execute(text("SELECT role, model_configuration_id FROM model_role"))
            .tuples()
            .all()
        )
    downgrade_postgres(
        database=POSTGRES_DB, config_name="alembic", revision=PREVIOUS_REVISION
    )
    try:
        yield engine
    finally:
        upgrade_postgres(database=POSTGRES_DB, config_name="alembic", revision="head")
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM llm_provider WHERE name = :name"),
                {"name": f"roles-{suffix}"},
            )
            conn.execute(text("DELETE FROM model_role"))
            for role, model_configuration_id in saved_roles:
                conn.execute(
                    text(
                        "INSERT INTO model_role (role, model_configuration_id) "
                        "VALUES (:role, :model_id)"
                    ),
                    {"role": role, "model_id": model_configuration_id},
                )
        engine.dispose()


def _insert_model(
    conn: Connection, provider_id: int, name: str, flows: list[str]
) -> int:
    model_id = conn.execute(
        text(
            "INSERT INTO model_configuration (llm_provider_id, name, is_visible) "
            "VALUES (:provider_id, :name, true) RETURNING id"
        ),
        {"provider_id": provider_id, "name": name},
    ).scalar_one()
    for flow in flows:
        conn.execute(
            text(
                "INSERT INTO llm_model_flow "
                "(llm_model_flow_type, model_configuration_id, is_default) "
                "VALUES (:flow, :model_id, false)"
            ),
            {"flow": flow, "model_id": model_id},
        )
    return model_id


def _make_default(conn: Connection, model_id: int, flow: str) -> None:
    conn.execute(
        text(
            "UPDATE llm_model_flow SET is_default = false WHERE llm_model_flow_type = :flow"
        ),
        {"flow": flow},
    )
    conn.execute(
        text(
            "UPDATE llm_model_flow SET is_default = true "
            "WHERE llm_model_flow_type = :flow AND model_configuration_id = :id"
        ),
        {"flow": flow, "id": model_id},
    )


def test_defaults_become_roles(engine: Engine, suffix: str) -> None:
    with engine.begin() as conn:
        conn.execute(text("UPDATE image_generation_config SET is_default = false"))
        provider_id = conn.execute(
            text(
                "INSERT INTO llm_provider (name, provider) "
                "VALUES (:name, 'openai') RETURNING id"
            ),
            {"name": f"roles-{suffix}"},
        ).scalar_one()
        chat = _insert_model(
            conn,
            provider_id,
            f"chat-{suffix}",
            ["CHAT", "VISION", "CHAT_NAMING", "SEARCH_SELECTION", "CRAFT"],
        )
        decision = _insert_model(conn, provider_id, f"decision-{suffix}", ["DECISION"])
        image = _insert_model(
            conn, provider_id, f"image-{suffix}", ["IMAGE_GENERATION", "CONTEXTUAL_RAG"]
        )
        for flow in ("CHAT", "VISION", "CHAT_NAMING", "SEARCH_SELECTION", "CRAFT"):
            _make_default(conn, chat, flow)
        _make_default(conn, decision, "DECISION")
        conn.execute(
            text(
                "INSERT INTO image_generation_config "
                "(image_provider_id, model_configuration_id, is_default) "
                "VALUES (:id, :model_id, true)"
            ),
            {"id": f"image-{suffix}", "model_id": image},
        )

    upgrade_postgres(
        database=POSTGRES_DB, config_name="alembic", revision=KEPT_FLAGS_REVISION
    )

    with engine.connect() as conn:
        roles: dict[str, int | None] = dict(
            conn.execute(text("SELECT role, model_configuration_id FROM model_role"))
            .tuples()
            .all()
        )
        flows = {
            (model_id, flow)
            for model_id, flow in conn.execute(
                text(
                    "SELECT model_configuration_id, llm_model_flow_type "
                    "FROM llm_model_flow WHERE model_configuration_id = ANY(:ids)"
                ),
                {"ids": [chat, decision, image]},
            ).all()
        }
        kept_defaults = set(
            conn.execute(
                text(
                    "SELECT model_configuration_id, llm_model_flow_type "
                    "FROM llm_model_flow "
                    "WHERE is_default AND model_configuration_id = ANY(:ids)"
                ),
                {"ids": [chat, decision, image]},
            )
            .tuples()
            .all()
        )
        image_default = conn.execute(
            text(
                "SELECT image_provider_id FROM image_generation_config WHERE is_default"
            )
        ).scalar_one()

    assert roles == {
        "CHAT": chat,
        "IMAGE_PROCESSING": chat,
        "CHAT_NAMING": chat,
        "SEARCH_SELECTION": chat,
        "IMAGE_GENERATION": image,
    }
    assert flows == {
        (chat, "CHAT"),
        (chat, "VISION"),
        (decision, "DECISION"),
        (image, "IMAGE_GENERATION"),
    }
    assert kept_defaults == {(chat, "CHAT"), (chat, "VISION"), (decision, "DECISION")}
    assert image_default == f"image-{suffix}"

    # The current code writes neither kept flag; the server defaults fill them.
    with Session(engine) as session:
        create_image_generation_config__no_commit(session, f"probe-{suffix}", decision)
        session.commit()
    with engine.connect() as conn:
        probe_flags = conn.execute(
            text(
                "SELECT c.is_default, f.is_default FROM image_generation_config c "
                "JOIN llm_model_flow f "
                "ON f.model_configuration_id = c.model_configuration_id "
                "AND f.llm_model_flow_type = 'IMAGE_GENERATION' "
                "WHERE c.image_provider_id = :id"
            ),
            {"id": f"probe-{suffix}"},
        ).one()
    assert tuple(probe_flags) == (False, False)
