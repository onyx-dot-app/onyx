"""The voice WebSockets read the default STT and TTS models from the
schema of the connecting user's tenant."""

from collections.abc import AsyncGenerator, Generator
from contextlib import contextmanager
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, Table, create_engine, text
from sqlalchemy.orm import Session

from onyx.auth.users import current_user_from_websocket
from onyx.db.engine import sql_engine
from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string
from onyx.db.enums import AccountType, ModelRole
from onyx.db.models import (
    Base,
    LLMProvider,
    ModelConfiguration,
    ModelRoleAssignment,
    User,
)
from onyx.llm.constants import LlmProviderNames
from onyx.server.manage.voice.websocket_api import router
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR
from tests.external_dependency_unit.db.shard_test_utils import temporary_database

TENANT_ID = f"tenant_{uuid4()}"


def _voice_tables() -> list[Table]:
    """The tables the voice model lookup reads, with their foreign key targets."""
    tables = {
        Base.metadata.tables[name]
        for name in (
            "model_role",
            "model_configuration",
            "llm_provider",
            "llm_provider__persona",
            "llm_model_flow",
        )
    }
    pending = list(tables)
    while pending:
        for foreign_key in pending.pop().foreign_keys:
            target = foreign_key.column.table
            assert isinstance(target, Table)
            if target not in tables:
                tables.add(target)
                pending.append(target)
    return list(tables)


@pytest.fixture
def tenant_database(monkeypatch: pytest.MonkeyPatch) -> Generator[Engine, None, None]:
    """One database that holds an empty public schema and a tenant schema,
    as a multi-tenant shard does. Every engine lookup resolves to it."""
    with contextmanager(temporary_database)("voice_ws_tenant") as name:
        engine = create_engine(build_connection_string(db_api=SYNC_DB_API, db=name))
        try:
            with engine.begin() as connection:
                connection.execute(text(f'CREATE SCHEMA "{TENANT_ID}"'))
            Base.metadata.create_all(
                engine.execution_options(schema_translate_map={None: TENANT_ID}),
                tables=_voice_tables(),
            )
            monkeypatch.setattr(sql_engine, "MULTI_TENANT", True)
            monkeypatch.setattr(
                sql_engine.SqlEngine, "get_engine", classmethod(lambda _cls: engine)
            )
            monkeypatch.setattr(
                sql_engine, "get_engine_for_tenant", lambda _tenant_id: engine
            )
            yield engine
        finally:
            engine.dispose()


def _assign_keyless_voice_model(engine: Engine, role: ModelRole) -> None:
    tenant_engine = engine.execution_options(schema_translate_map={None: TENANT_ID})
    with Session(tenant_engine) as session:
        provider = LLMProvider(
            name=f"voice-{uuid4().hex[:8]}",
            provider=LlmProviderNames.OPENAI.value,
            is_public=True,
        )
        session.add(provider)
        session.flush()
        model = ModelConfiguration(llm_provider_id=provider.id, name="voice-model")
        session.add(model)
        session.flush()
        session.add(ModelRoleAssignment(role=role, model_configuration_id=model.id))
        session.commit()


def _app_for_tenant_user() -> FastAPI:
    async def tenant_user() -> AsyncGenerator[User, None]:
        token = CURRENT_TENANT_ID_CONTEXTVAR.set(TENANT_ID)
        try:
            yield User(
                id=uuid4(),
                email="voice-user@example.com",
                hashed_password="unused",
                is_active=True,
                is_verified=True,
                is_superuser=False,
                account_type=AccountType.STANDARD,
                effective_permissions=[],
            )
        finally:
            CURRENT_TENANT_ID_CONTEXTVAR.reset(token)

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[current_user_from_websocket] = tenant_user
    return app


@pytest.mark.parametrize(
    ("path", "role", "expected_error"),
    [
        (
            "/voice/transcribe/stream",
            ModelRole.STT,
            "Speech-to-text provider has no API key configured",
        ),
        (
            "/voice/synthesize/stream",
            ModelRole.TTS,
            "Text-to-speech provider has no API key configured",
        ),
    ],
)
def test_voice_websocket_reads_the_tenant_schema(
    tenant_database: Engine, path: str, role: ModelRole, expected_error: str
) -> None:
    # The model has no API key, so the error names the tenant's provider.
    # Only the tenant schema holds the model, so the reply proves where the
    # endpoint looked.
    _assign_keyless_voice_model(tenant_database, role)

    with TestClient(_app_for_tenant_user()) as client:
        with client.websocket_connect(path) as websocket:
            assert websocket.receive_json() == {
                "type": "error",
                "message": expected_error,
            }
