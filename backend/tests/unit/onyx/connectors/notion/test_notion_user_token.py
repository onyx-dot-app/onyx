"""The Notion connector on a personal index user's token (N2), against the
mock Notion server."""

from datetime import datetime, timedelta, timezone

import pytest

from onyx.connectors.exceptions import CredentialExpiredError, CredentialInvalidError
from onyx.connectors.interfaces import IntegrationTokenConnector
from onyx.connectors.notion.connector import NotionConnector
from onyx.connectors.notion.models import NotionSearchObjectType
from onyx.connectors.notion.source_operations import NotionApiError
from tests.unit.onyx.connectors.notion.notion_mock_helpers import (
    FakeTokenSource,
    MockNotion,
)

_SHARED = "11111111-1111-4111-8111-111111111111"
_OTHER = "22222222-2222-4222-8222-222222222222"
_CORPUS = {
    "members": [{"id": "alice", "email": "alice@example.com"}],
    "pages": [
        {
            "id": _SHARED,
            "title": "Shared",
            "text": ["Hi."],
            "access": {"alice": "full"},
        },
        {"id": _OTHER, "title": "Other", "access": {"alice": "full"}},
    ],
}


def _user_connector(token_source: FakeTokenSource) -> NotionConnector:
    connector = NotionConnector(recursive_index_enabled=False)
    connector.set_integration_token_source(token_source)
    return connector


def _listed_ids(connector: NotionConnector) -> set[str]:
    return {
        page["id"]
        for response in connector.source_operations.iter_search(
            object_type=NotionSearchObjectType.PAGE
        )
        for page in response.results
    }


@pytest.fixture
def alice(mock_notion: MockNotion) -> dict:
    mock_notion.load(_CORPUS)
    return mock_notion.connect("alice", [_SHARED])


def test_notion_is_an_integration_token_connector() -> None:
    assert issubclass(NotionConnector, IntegrationTokenConnector)


def test_user_token_reads_only_the_user_shared_pages(alice: dict) -> None:
    connector = _user_connector(FakeTokenSource(alice["access_token"]))

    assert connector.uses_user_token
    assert _listed_ids(connector) == {_SHARED}
    with pytest.raises(NotionApiError) as error:
        connector.source_operations.get_page(page_id=_OTHER, fast=True)
    assert error.value.status_code == 404


def test_token_is_reused_until_it_is_read_again(alice: dict) -> None:
    source = FakeTokenSource(alice["access_token"])
    connector = _user_connector(source)

    for _ in range(3):
        connector.source_operations.get_bot_user(fast=True)

    assert source.reads == 1


def test_token_close_to_expiry_is_read_each_time(alice: dict) -> None:
    source = FakeTokenSource(
        alice["access_token"],
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=30),
    )
    connector = _user_connector(source)

    connector.source_operations.get_bot_user(fast=True)
    connector.source_operations.get_bot_user(fast=True)

    assert source.reads == 2


def test_refused_token_is_read_again_after_a_refresh_elsewhere(
    mock_notion: MockNotion, alice: dict
) -> None:
    source = FakeTokenSource(alice["access_token"])
    connector = _user_connector(source)
    connector.source_operations.get_bot_user(fast=True)

    # Another worker refreshes: Notion rotates the tokens, and the old access
    # token stops working.
    source.access_token = mock_notion.refresh(alice["refresh_token"])["access_token"]

    me = connector.source_operations.get_bot_user(fast=True)
    assert me["type"] == "bot"
    assert source.reads == 2


def test_revoked_token_raises_credential_expired(
    mock_notion: MockNotion, alice: dict
) -> None:
    connector = _user_connector(FakeTokenSource(alice["access_token"]))
    mock_notion.revoke(alice["access_token"])

    with pytest.raises(CredentialExpiredError):
        connector.source_operations.get_page(page_id=_SHARED, fast=True)
    with pytest.raises(CredentialExpiredError):
        connector.validate_connector_settings()


def test_missing_capability_raises_credential_invalid(
    mock_notion: MockNotion, alice: dict
) -> None:
    connector = _user_connector(FakeTokenSource(alice["access_token"]))
    mock_notion.faults({"status": 403, "code": "restricted_resource", "count": None})

    with pytest.raises(CredentialInvalidError):
        connector.source_operations.get_page(page_id=_SHARED, fast=True)


def test_admin_token_path_keeps_notion_api_errors(mock_notion: MockNotion) -> None:
    mock_notion.load(_CORPUS)
    mock_notion.connect(None, [_SHARED], kind="internal", access_token="secret_admin")
    connector = NotionConnector(recursive_index_enabled=False)
    connector.load_credentials({"notion_integration_token": "secret_wrong"})

    assert not connector.uses_user_token
    with pytest.raises(NotionApiError) as error:
        connector.source_operations.get_page(page_id=_SHARED, fast=True)
    assert error.value.status_code == 401


def test_get_block_reads_a_page_as_a_child_page_block(alice: dict) -> None:
    connector = _user_connector(FakeTokenSource(alice["access_token"]))

    block = connector.source_operations.get_block(block_id=_SHARED, fast=True)

    assert block["type"] == "child_page"
    assert block["in_trash"] is False
