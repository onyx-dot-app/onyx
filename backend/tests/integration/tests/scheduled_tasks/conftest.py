from collections.abc import Generator
from uuid import uuid4

import pytest

from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.enums import PluginInstallationPolicy
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_mcp_integration,
)


@pytest.fixture(autouse=True)
def _db_access() -> Generator[None, None, None]:
    SqlEngine.init_engine(pool_size=10, max_overflow=5)
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)
    try:
        yield
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


@pytest.fixture
def task_integration() -> Generator[int, None, None]:
    """An MCP integration with one action that each user has on."""
    with get_session_with_current_tenant() as db_session:
        integration, _ = make_mcp_integration(
            db_session,
            server_url=f"https://{uuid4().hex[:8]}.example.com/mcp",
            name=f"task-mcp-{uuid4().hex[:6]}",
            tools=("send_report",),
        )
        give_access(
            db_session,
            [integration],
            published=True,
            installation_policy=PluginInstallationPolicy.DEFAULT,
        )
        integration_id = integration.id
    try:
        yield integration_id
    finally:
        with get_session_with_current_tenant() as db_session:
            delete_integrations(db_session, [integration_id])
