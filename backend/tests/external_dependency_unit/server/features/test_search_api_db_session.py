"""The search endpoints keep no transaction open while search runs.

Search runs LLM, embedding and index calls that can take minutes. A request
session that stays open across them keeps a connection checked out, idle in
transaction, for the whole search. Runs the real routes against real Postgres
and reads the pool's checked-out count from inside the search call.
"""

from typing import Any, cast
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from onyx.auth.users import current_user
from onyx.context.search.models import SearchDocsResponse
from onyx.db.engine import sql_engine
from onyx.db.engine.sql_engine import SqlEngine
from onyx.db.models import User
from onyx.llm.models import ToolResult
from onyx.server import api_key_usage
from onyx.server.features.search import api as search_api
from onyx.server.query_and_chat.token_limit import check_token_rate_limits
from onyx.tools.tool_implementations.search.search_tool import SearchTool
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context")


@pytest.fixture
def search_user(db_session: Session, make_test_user: MakeTestUser) -> User:
    user = make_test_user("search-db-session")
    # Ends the fixture's transaction so the measurement starts from a free pool.
    db_session.commit()
    return user


def _search_app(user: User) -> FastAPI:
    app = FastAPI()
    app.include_router(search_api.router)
    app.dependency_overrides[current_user] = lambda: user
    # Only the sessions of the route and of the API key count are under test.
    app.dependency_overrides[check_token_rate_limits] = lambda: None
    return app


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/search", {"query": "quarterly revenue"}),
        ("/search/raw", {"query": "quarterly revenue"}),
    ],
)
@pytest.mark.parametrize("tenant_connection", [False, True])
def test_no_connection_checked_out_during_search(
    search_user: User, path: str, body: dict[str, Any], tenant_connection: bool
) -> None:
    pool = cast(QueuePool, SqlEngine.get_engine().pool)
    baseline = pool.checkedout()
    checked_out_during_search: list[int] = []
    count_api_call = MagicMock(
        side_effect=lambda **kwargs: kwargs["db_session"].execute(text("SELECT 1"))
    )

    def record_pool_state(*_args: object, **_kwargs: object) -> ToolResult:
        checked_out_during_search.append(pool.checkedout() - baseline)
        return ToolResult(
            content="",
            details=SearchDocsResponse(search_docs=[], citation_mapping={}),
        )

    with (
        # A session of a multi-tenant deployment connects when it opens.
        patch.object(
            sql_engine, "requires_schema_translation", return_value=tenant_connection
        ),
        patch.multiple(
            api_key_usage,
            is_usage_limits_enabled=MagicMock(return_value=True),
            get_api_key_from_request=MagicMock(return_value="key"),
            check_usage_and_raise=MagicMock(),
            record_usage=count_api_call,
        ),
        patch.object(SearchTool, "search", side_effect=record_pool_state),
        patch.object(search_api, "get_default_llm", return_value=MagicMock()),
        patch.object(search_api, "get_default_document_index"),
        patch.object(search_api, "check_llm_cost_limit_for_provider"),
        patch.object(search_api, "check_model_spend_limits"),
        TestClient(_search_app(search_user)) as client,
    ):
        response = client.post(path, json=body)

    assert response.status_code == 200, response.text
    assert response.json() == {"results": []}
    count_api_call.assert_called_once()
    assert checked_out_during_search == [0]
