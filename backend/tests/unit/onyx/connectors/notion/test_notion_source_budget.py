"""The Notion source API budget of a personal index user pair (N6)."""

from unittest.mock import MagicMock, patch

import pytest
from typing_extensions import override

from onyx.configs.constants import DocumentSource
from onyx.connectors import source_api_limiter
from onyx.connectors.interfaces import SourceApiLimiter
from onyx.connectors.notion.connector import NotionConnector
from onyx.connectors.notion.models import NOTION_LIMITER_API
from onyx.connectors.notion.source_operations import NotionApiError
from onyx.connectors.source_api_limiter import NotionConnectionLimiter
from tests.unit.onyx.connectors.notion.notion_mock_helpers import (
    FakeTokenSource,
    MockNotion,
)

_PAGE = "30000000-0000-4000-8000-000000000001"


class RecordingLimiter(SourceApiLimiter):
    def __init__(self) -> None:
        self.acquired: list[tuple[str, int, str | None]] = []
        self.rate_limits: list[tuple[str, str | None, bool]] = []
        self.retry_afters: list[tuple[str, float]] = []

    @override
    def acquire(
        self,
        api: str,
        cost: int,
        user: str | None = None,
        request_count: int = 1,  # noqa: ARG002
        *,
        bulk: bool = False,  # noqa: ARG002
    ) -> None:
        self.acquired.append((api, cost, user))

    @override
    def report_rate_limit(
        self,
        api: str,
        user: str | None,
        user_scope: bool,
        count: int = 1,  # noqa: ARG002
    ) -> None:
        self.rate_limits.append((api, user, user_scope))

    @override
    def report_retry_after(self, api: str, seconds: float) -> None:
        self.retry_afters.append((api, seconds))


def _build(
    cc_pair_id: int, budget_key: str | None = None
) -> tuple[SourceApiLimiter | None, MagicMock]:
    with (
        patch.object(source_api_limiter, "SOURCE_API_LIMITER_ENABLED", True),
        patch.object(source_api_limiter, "RedisSourceApiLimiter") as redis_limiter,
        patch.object(source_api_limiter, "get_current_tenant_id", return_value="t"),
    ):
        built = source_api_limiter.build_source_api_limiter(
            DocumentSource.NOTION, 7, cc_pair_id=cc_pair_id, budget_key=budget_key
        )
    return built, redis_limiter


def test_admin_notion_connector_gets_no_budget() -> None:
    built, redis_limiter = _build(cc_pair_id=3)

    assert built is None
    redis_limiter.assert_not_called()


def test_user_pair_shares_the_integration_window_and_has_its_own_connection() -> None:
    built, redis_limiter = _build(cc_pair_id=3, budget_key="integration:9")

    assert isinstance(built, NotionConnectionLimiter)
    kwargs = redis_limiter.call_args.kwargs
    assert kwargs["credential_key"] == "integration:9"
    assert kwargs["pause_key"] == "integration:9"
    budget = kwargs["budgets"][NOTION_LIMITER_API]
    assert budget.per_user == 120
    assert budget.count_requests

    built.acquire(NOTION_LIMITER_API, 1)
    redis_limiter.return_value.acquire.assert_called_once_with(
        NOTION_LIMITER_API, 1, "cc_pair:3", 1, bulk=False
    )


@pytest.fixture
def user_connector(mock_notion: MockNotion) -> tuple[NotionConnector, RecordingLimiter]:
    mock_notion.load(
        {
            "members": [{"id": "alice", "email": "alice@example.com"}],
            "pages": [{"id": _PAGE, "title": "Page", "access": {"alice": "full"}}],
        }
    )
    token = mock_notion.connect("alice", [_PAGE])["access_token"]
    limiter = RecordingLimiter()
    connector = NotionConnector(recursive_index_enabled=False)
    # The factory sets the limiter after the token source.
    connector.set_integration_token_source(FakeTokenSource(token))
    connector.set_source_api_limiter(limiter)
    return connector, limiter


def test_each_request_spends_from_the_budget(
    user_connector: tuple[NotionConnector, RecordingLimiter],
) -> None:
    connector, limiter = user_connector

    connector.source_operations.get_page(page_id=_PAGE)
    connector.source_operations.get_bot_user()

    assert limiter.acquired == [(NOTION_LIMITER_API, 1, None)] * 2


def test_fast_requests_never_wait_for_the_budget(
    user_connector: tuple[NotionConnector, RecordingLimiter],
) -> None:
    connector, limiter = user_connector

    connector.source_operations.get_page(page_id=_PAGE, fast=True)

    assert limiter.acquired == []


def test_rate_limit_cuts_the_window_and_pauses_for_retry_after(
    mock_notion: MockNotion,
    user_connector: tuple[NotionConnector, RecordingLimiter],
) -> None:
    connector, limiter = user_connector
    mock_notion.faults({"status": 429, "retry_after_s": 3, "count": 2})

    page = connector.source_operations.get_page(page_id=_PAGE)

    assert page["id"] == _PAGE
    assert len(limiter.acquired) == 3
    assert limiter.rate_limits == [(NOTION_LIMITER_API, None, False)] * 2
    assert limiter.retry_afters == [(NOTION_LIMITER_API, 3.0)] * 2


def test_rate_limit_on_every_try_raises(
    mock_notion: MockNotion,
    user_connector: tuple[NotionConnector, RecordingLimiter],
) -> None:
    connector, limiter = user_connector
    mock_notion.faults({"status": 429, "retry_after_s": 0, "count": None})

    with pytest.raises(NotionApiError) as error:
        connector.source_operations.get_page(page_id=_PAGE)

    assert error.value.is_rate_limited
    assert len(limiter.acquired) == 5
