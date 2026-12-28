import secrets
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Column, MetaData, String, Table, select
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from ee.onyx.auth.users import generate_anonymous_user_jwt_token
from ee.onyx.server.enterprise_settings import api as enterprise_settings
from ee.onyx.server.middleware import tenant_tracking
from onyx.auth import users
from onyx.configs.constants import ANONYMOUS_USER_COOKIE_NAME
from onyx.db import auth
from onyx.db.engine import sql_engine
from onyx.server.manage import get_state
from onyx.utils.logger import setup_logger
from shared_configs import contextvars
from tests.external_dependency_unit.async_client_utils import (
    dispose_async_clients_lifespan,
)
from tests.external_dependency_unit.db.shard_test_utils import (
    create_schema,
    drop_schema,
)


def test_workspace_routing(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (
        tenant_tracking,
        enterprise_settings,
        users,
        get_state,
        sql_engine,
        contextvars,
    ):
        monkeypatch.setattr(module, "MULTI_TENANT", True)
    monkeypatch.setattr(tenant_tracking, "is_tenant_gated", lambda _: False)
    app = FastAPI(lifespan=dispose_async_clients_lifespan)
    app.add_middleware(tenant_tracking.tenant_id_middleware, logger=setup_logger())
    app.get("/auth/type")(get_state.get_auth_type)
    app.get("/enterprise-settings")(enterprise_settings.ee_fetch_settings)
    app.get("/custom-analytics-script")(
        enterprise_settings.fetch_custom_analytics_script
    )
    probe = Table("workspace_probe", MetaData(), Column("marker", String))

    @app.get("/bootstrap")
    async def bootstrap(session: AsyncSession = Depends(auth.get_auth_session)) -> bool:
        return (
            contextvars.CURRENT_TENANT_ID_CONTEXTVAR.get() is None
            and session.sync_session.bind is None
        )

    @app.get("/probe")
    async def read(
        session: Session = Depends(sql_engine.get_session),
        auth_session: AsyncSession = Depends(auth.get_auth_session),
    ) -> list[str | None]:
        query = select(probe.c.marker)
        return [
            session.scalar(query),
            await auth_session.scalar(query),
        ]

    engine = sql_engine.SqlEngine.get_engine()
    tenant_id = f"tenant_{uuid4()}"
    monkeypatch.setattr("ee.onyx.auth.users.USER_AUTH_SECRET", secrets.token_hex(32))
    cookie = generate_anonymous_user_jwt_token(tenant_id)
    create_schema(engine, tenant_id)
    try:
        with engine.begin() as connection:
            connection = connection.execution_options(
                schema_translate_map={None: tenant_id}
            )
            probe.create(connection)
            connection.execute(probe.insert().values(marker="workspace"))
        with TestClient(app) as client:
            assert client.get("/auth/type").status_code == 200
            assert client.get("/enterprise-settings").status_code == 403
            assert client.get("/custom-analytics-script").json() is None
            assert (
                client.get("/bootstrap", params={"tenant_id": tenant_id}).json() is True
            )
            assert client.get("/probe").status_code == 403
            # An existing workspace without a credential table is a database fault.
            headers = {"Authorization": f"Bearer onyx_pat_{tenant_id}.random"}
            with pytest.raises(ProgrammingError):
                client.get("/probe", headers=headers)
            result = client.get(
                "/probe",
                params={"tenant_id": "public"},
                headers={"Cookie": f"{ANONYMOUS_USER_COOKIE_NAME}={cookie}"},
            )
            assert result.json() == ["workspace"] * 2
    finally:
        drop_schema(engine, tenant_id)
    with TestClient(app) as client:
        assert client.get("/probe", headers=headers).status_code == 401
