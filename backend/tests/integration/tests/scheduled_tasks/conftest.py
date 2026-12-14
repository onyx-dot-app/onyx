from collections.abc import Generator
from uuid import UUID, uuid4

import pytest

from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_mcp_integration,
)
from tests.integration.common_utils.integration_rows import action_ids
from tests.integration.common_utils.test_models import DATestUser


@pytest.fixture(autouse=True)
def _db_access() -> Generator[None, None, None]:
    SqlEngine.init_engine(pool_size=10, max_overflow=5)
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)
    try:
        yield
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


@pytest.fixture
def task_integration(admin_user: DATestUser) -> Generator[int, None, None]:
    """An MCP integration with one action that the admin connected."""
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
            for_everyone=True,
            turned_on_for=[UUID(admin_user.id)],
        )
        integration_id = integration.id
    try:
        yield integration_id
    finally:
        with get_session_with_current_tenant() as db_session:
            delete_integrations(db_session, [integration_id])


@pytest.fixture
def send_report(task_integration: int) -> int:
    """The action id of the send_report tool of the task integration, which
    settings and policies name."""
    return action_ids(task_integration)["send_report"]
