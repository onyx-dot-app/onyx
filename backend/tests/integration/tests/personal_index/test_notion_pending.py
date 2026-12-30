"""Notion personal index scenarios that wait for unbuilt pieces (plan
notion.md section 9, scenarios 8 to 10). Each is xfail(strict): when its
piece lands, the test passes and the strict mark fails, so the mark goes
with that PR."""

from collections.abc import Iterator

import pytest

from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.document_index import DocumentIndexClient
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.notion_mock import (
    MockNotion,
    NotionTemplate,
    create_notion_integration,
    create_notion_template,
    ee_tests_on,
    finish_sign_in,
    normalize_id,
    pair_page_ids,
    poll,
    route_workers_to_mock,
    running_mock_notion,
    search,
    sign_in_and_connect,
    ssrf_protection_disabled,
    wait_for_successful_attempts,
)
from tests.integration.common_utils.test_models import DATestUser

pytestmark = pytest.mark.skipif(
    not ee_tests_on(), reason="The personal index re-check is enterprise only"
)

route_workers_to_mock()

_FIRST = "b1111111-1111-4111-8111-111111111111"
_SECOND = "b2222222-2222-4222-8222-222222222222"
_TASKS = "b3333333-3333-4333-8333-333333333333"
_ROW = "b4444444-4444-4444-8444-444444444444"
_CORPUS = {
    "members": [{"id": "alice", "email": "alice@example.com", "name": "Alice"}],
    "pages": [
        {
            "id": _FIRST,
            "title": "Ferry timetable",
            "text": ["The ferry timetable of the gallowmere route."],
            "access": {"alice": "full"},
        },
        {
            "id": _SECOND,
            "title": "Canal permits",
            "text": ["Canal permits for the wickerhaven lock."],
            "access": {"alice": "full"},
        },
        {
            "id": _ROW,
            "title": "Inline task row",
            "parent": _TASKS,
            "text": ["A row of the inline tasks database about tamberlyn."],
        },
    ],
    "databases": [
        {
            "id": _TASKS,
            "title": "Inline tasks",
            "parent": _FIRST,
            "access": {},
        }
    ],
}


@pytest.fixture(autouse=True)
def _reset_first(reset: None) -> None:  # noqa: ARG001
    """Reset before the user fixtures run; the reset removes the test's
    templates, pairs and documents."""


@pytest.fixture(scope="module")
def mock_notion_url() -> Iterator[str]:
    with running_mock_notion() as url:
        yield url


@pytest.fixture
def notion(mock_notion_url: str) -> MockNotion:
    mock = MockNotion(mock_notion_url)
    mock.reset()
    mock.load(_CORPUS)
    mock.admin_connection([_FIRST, _SECOND])
    return mock


@pytest.fixture
def template(admin_user: DATestUser, notion: MockNotion) -> Iterator[NotionTemplate]:
    """The reset of the next test removes the template and its integration:
    the integration cannot go while the template uses it."""
    with ssrf_protection_disabled(admin_user):
        integration_id = create_notion_integration(admin_user, notion.url)
        yield create_notion_template(admin_user, integration_id)


@pytest.mark.xfail(
    strict=True,
    reason="Needs G3: a new sign-in of a connected user does not start a "
    "listing, so new pages wait for the next relist (one day).",
)
def test_choose_pages_again_lists_the_new_pages(
    notion: MockNotion, template: NotionTemplate, mock_llm: MockLLMScript
) -> None:
    """Scenario 8."""
    alice = UserManager.create(name="pi_notion_alice")
    pair_id = sign_in_and_connect(notion, template, alice, "alice", [_FIRST])
    wait_for_successful_attempts(pair_id, 1)

    response = client.post(
        f"{API_SERVER_URL}/integrations/{template.integration_id}/oauth/start",
        json={},
        headers=alice.headers,
    )
    response.raise_for_status()
    finish_sign_in(
        notion,
        alice,
        response.json()["authorization_url"],
        "alice",
        [_FIRST, _SECOND],
    )

    poll(
        lambda: pair_page_ids(pair_id),
        lambda pages: normalize_id(_SECOND) in pages,
        "The new sign-in did not list the new page",
        timeout_s=120,
    )
    assert normalize_id(_SECOND) in search(mock_llm, alice, "wickerhaven").page_ids


@pytest.mark.xfail(
    strict=True,
    reason="Needs G6 (second_listing_after_s): one listing misses a share "
    "that Notion search does not show yet.",
)
def test_second_listing_finds_a_share_that_search_showed_late(
    notion: MockNotion, template: NotionTemplate
) -> None:
    """Scenario 9."""
    notion.settings(search_lag_s=20)
    alice = UserManager.create(name="pi_notion_alice")
    pair_id = sign_in_and_connect(notion, template, alice, "alice", [_FIRST, _SECOND])
    wait_for_successful_attempts(pair_id, 1)
    assert normalize_id(_SECOND) not in pair_page_ids(pair_id)

    poll(
        lambda: pair_page_ids(pair_id),
        lambda pages: normalize_id(_SECOND) in pages,
        "No second listing found the late share",
        timeout_s=120,
    )


def test_template_stores_no_inline_database_rows(
    template: NotionTemplate, document_index_client: DocumentIndexClient
) -> None:
    """Scenario 10. The page names its inline database and the database's
    columns; the row's values stay in the row's own document."""
    stored = pair_page_ids(template.content_pair_id)
    assert normalize_id(_FIRST) in stored
    assert normalize_id(_ROW) in stored

    page_text = " ".join(
        chunk["content"]
        for chunk in document_index_client.get_chunks_by_document_id([_FIRST])
    )
    assert "Database Inline tasks: columns" in page_text
    assert "Inline task row" not in page_text
    database_text = " ".join(
        chunk["content"]
        for chunk in document_index_client.get_chunks_by_document_id([_TASKS])
    )
    assert "Database Inline tasks: columns" in database_text
    assert "Inline task row" not in database_text
