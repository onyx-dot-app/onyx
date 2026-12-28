import pytest
from fastapi import Depends, FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from onyx.db.auth import get_auth_session
from onyx.db.engine import async_sql_engine, sql_engine
from onyx.server.utils import BasicAuthenticationError
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tenant_id", [None, "public", "tenant_template", "tenant_invalid"]
)
async def test_workspace_sessions_refuse_shared_context(
    tenant_id: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shared_configs.contextvars.MULTI_TENANT", True)
    monkeypatch.setattr(sql_engine, "MULTI_TENANT", True)
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
    try:
        with pytest.raises(BasicAuthenticationError):
            with sql_engine.get_session_with_current_tenant():
                pytest.fail("Opened a workspace session")
        with pytest.raises(BasicAuthenticationError):
            async with async_sql_engine.get_async_session_context_manager():
                pytest.fail("Opened an async workspace session")
        with pytest.raises(BasicAuthenticationError):
            with sql_engine.get_db_readonly_user_session_with_current_tenant():
                pytest.fail("Opened a read-only workspace session")
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


def test_request_session_does_not_accept_a_tenant_parameter() -> None:
    app = FastAPI()

    @app.get("/")
    async def endpoint(
        session: AsyncSession = Depends(get_auth_session),
    ) -> None:
        pass

    assert not app.openapi()["paths"]["/"]["get"].get("parameters")
