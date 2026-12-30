"""The Notion personal index end to end on the mock Notion server (plan
notion.md section 9, scenarios 1 to 7 and 11). An admin content credential
fetches each page one time (the content pair); each user signs in through
Notion's page picker, and the user's pair lists only the pages that the
user shared."""

from collections.abc import Iterator

import pytest

from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.notion_mock import (
    MockNotion,
    NotionTemplate,
    create_notion_integration,
    create_notion_template,
    document_exists,
    ee_tests_on,
    finish_sign_in,
    member_template_state,
    normalize_id,
    pair_page_ids,
    poll,
    route_workers_to_mock,
    running_mock_notion,
    search,
    sign_in_and_connect,
    ssrf_protection_disabled,
    start_reconnect,
    successful_attempts,
    wait_for_successful_attempts,
)
from tests.integration.common_utils.test_models import DATestUser

pytestmark = pytest.mark.skipif(
    not ee_tests_on(), reason="The personal index re-check is enterprise only"
)

route_workers_to_mock()

_SHARED = "a1111111-1111-4111-8111-111111111111"
_HARBOR = "a2222222-2222-4222-8222-222222222222"
_DREDGING = "a3333333-3333-4333-8333-333333333333"
_QUARRY = "a4444444-4444-4444-8444-444444444444"
_TOP_PAGES = [_SHARED, _HARBOR, _QUARRY]
_CORPUS = {
    "members": [
        {"id": "alice", "email": "alice@example.com", "name": "Alice"},
        {"id": "bob", "email": "bob@example.com", "name": "Bob"},
        {"id": "carol", "email": "carol@example.com", "name": "Carol"},
    ],
    "pages": [
        {
            "id": _SHARED,
            "title": "Lighthouse budget",
            "text": ["The lighthouse budget for the zephyrine year."],
            "access": {"alice": "full", "bob": "full", "carol": "full"},
        },
        {
            "id": _HARBOR,
            "title": "Harbor plans",
            "text": ["Harbor plans for the marmalite pier."],
            "access": {"alice": "full"},
        },
        {
            "id": _DREDGING,
            "title": "Harbor dredging schedule",
            "parent": _HARBOR,
            "text": ["The dredging schedule of the quillowort channel."],
        },
        {
            "id": _QUARRY,
            "title": "Quarry notes",
            "text": ["Quarry notes about the basaltine ridge."],
            "access": {"alice": "full"},
        },
    ],
}


@pytest.fixture(autouse=True)
def _reset_first(reset: None) -> None:  # noqa: ARG001
    """Reset before the user fixtures run, so the reset never deletes the
    users that a test asked for. The reset removes the templates, pairs and
    documents of the test."""


@pytest.fixture(scope="module")
def mock_notion_url() -> Iterator[str]:
    with running_mock_notion() as url:
        yield url


@pytest.fixture
def notion(mock_notion_url: str) -> MockNotion:
    mock = MockNotion(mock_notion_url)
    mock.reset()
    mock.load(_CORPUS)
    mock.admin_connection(_TOP_PAGES)
    return mock


@pytest.fixture
def template(admin_user: DATestUser, notion: MockNotion) -> Iterator[NotionTemplate]:
    """The reset of the next test removes the template and its integration:
    the integration cannot go while the template uses it."""
    with ssrf_protection_disabled(admin_user):
        integration_id = create_notion_integration(admin_user, notion.url)
        yield create_notion_template(admin_user, integration_id)


def _reader(
    notion: MockNotion,
    template: NotionTemplate,
    member_id: str,
    page_ids: list[str],
) -> tuple[DATestUser, int]:
    """A new Onyx user who signs in as the Notion member, shares
    ``page_ids`` and waits for the first listing."""
    user = UserManager.create(name=f"pi_notion_{member_id}")
    pair_id = sign_in_and_connect(notion, template, user, member_id, page_ids)
    wait_for_successful_attempts(pair_id, 1)
    return user, pair_id


def test_two_users_share_one_fetched_page(
    notion: MockNotion, template: NotionTemplate, mock_llm: MockLLMScript
) -> None:
    """Scenario 1."""
    fetches = notion.admin_stats()["by_route"].get("GET /v1/blocks/{block_id}/children")
    alice, alice_pair = _reader(notion, template, "alice", [_SHARED])
    bob, bob_pair = _reader(notion, template, "bob", [_SHARED])
    carol = UserManager.create(name="pi_notion_carol")

    shared = normalize_id(_SHARED)
    assert pair_page_ids(alice_pair) == {shared}
    assert pair_page_ids(bob_pair) == {shared}
    assert shared in pair_page_ids(template.content_pair_id)
    # The user pairs list ids only: the content pair fetched the page alone.
    assert (
        notion.admin_stats()["by_route"].get("GET /v1/blocks/{block_id}/children")
        == fetches
    )
    for member_id in ("alice", "bob"):
        by_route = notion.stats(member_id)["by_route"]
        assert "GET /v1/blocks/{block_id}/children" not in by_route, by_route

    assert shared in search(mock_llm, alice, "lighthouse zephyrine").page_ids
    assert shared in search(mock_llm, bob, "lighthouse zephyrine").page_ids
    assert shared not in search(mock_llm, carol, "lighthouse zephyrine").page_ids


def test_user_finds_only_the_subtree_that_they_picked(
    notion: MockNotion, template: NotionTemplate, mock_llm: MockLLMScript
) -> None:
    """Scenario 2."""
    alice, alice_pair = _reader(notion, template, "alice", [_HARBOR])

    assert pair_page_ids(alice_pair) == {
        normalize_id(_HARBOR),
        normalize_id(_DREDGING),
    }
    assert normalize_id(_DREDGING) in search(mock_llm, alice, "quillowort").page_ids
    assert normalize_id(_QUARRY) not in search(mock_llm, alice, "basaltine").page_ids


def test_check_shows_shared_pages_before_the_first_listing(
    notion: MockNotion, template: NotionTemplate, mock_llm: MockLLMScript
) -> None:
    """Scenario 3: before the user's first listing ends, a search checks
    each content page with the user's token."""
    # The first search call of Alice's listing waits, so the listing is not
    # done while she searches. Under the 30 s call timeout.
    notion.faults(
        {
            "member_id": "alice",
            "method": "POST",
            "path_regex": "^/v1/search",
            "status": 200,
            "delay_s": 25,
            "count": 1,
        }
    )
    alice = UserManager.create(name="pi_notion_alice")
    pair_id = sign_in_and_connect(notion, template, alice, "alice", [_SHARED])
    assert successful_attempts(pair_id) == 0

    shown = search(mock_llm, alice, "lighthouse zephyrine")
    assert normalize_id(_SHARED) in shown.page_ids
    # Alice can read Quarry notes in Notion but did not share it.
    hidden = search(mock_llm, alice, "basaltine")
    assert normalize_id(_QUARRY) not in hidden.page_ids
    # Before the first listing, notices come from the window state, not the
    # results: a REVOKED notice would tell that a page she cannot read matched.
    assert hidden.reasons() == ["FIRST_LISTING"]
    assert pair_page_ids(pair_id) == set()

    wait_for_successful_attempts(pair_id, 1)
    assert pair_page_ids(pair_id) == {normalize_id(_SHARED)}
    notion.reset_stats()
    after = search(mock_llm, alice, "lighthouse zephyrine")
    assert normalize_id(_SHARED) in after.page_ids


def test_page_removed_from_the_connection_drops_at_retrieval(
    notion: MockNotion, template: NotionTemplate, mock_llm: MockLLMScript
) -> None:
    """Scenario 4."""
    alice, alice_pair = _reader(notion, template, "alice", [_SHARED])
    bob, bob_pair = _reader(notion, template, "bob", [_SHARED])
    shared = normalize_id(_SHARED)

    notion.shares(notion.member_token("alice"), remove=[_SHARED])

    dropped = search(mock_llm, alice, "lighthouse zephyrine")
    assert shared not in dropped.page_ids
    assert "REVOKED" in dropped.reasons()
    poll(
        lambda: pair_page_ids(alice_pair),
        lambda pages: shared not in pages,
        "The revoke task did not remove the page from Alice's pair",
    )
    assert shared in pair_page_ids(bob_pair)
    assert document_exists(_SHARED) or document_exists(shared)
    assert shared in search(mock_llm, bob, "lighthouse zephyrine").page_ids


@pytest.mark.parametrize("follows", [True, False])
def test_member_access_change(
    notion: MockNotion,
    template: NotionTemplate,
    mock_llm: MockLLMScript,
    follows: bool,
) -> None:
    """Scenario 5. With ``follows`` off, the test holds the known gap
    (Alice keeps the page), so the live answer of L2 changes one setting."""
    notion.settings(connection_follows_member_access=follows)
    alice, _ = _reader(notion, template, "alice", [_SHARED])

    notion.member_access("alice", [_SHARED], "none")
    result = search(mock_llm, alice, "lighthouse zephyrine")

    if follows:
        assert normalize_id(_SHARED) not in result.page_ids
        assert "REVOKED" in result.reasons()
    else:
        assert normalize_id(_SHARED) in result.page_ids


def test_rate_limited_check_hides_and_pauses(
    notion: MockNotion, template: NotionTemplate, mock_llm: MockLLMScript
) -> None:
    """Scenario 6."""
    alice, alice_pair = _reader(notion, template, "alice", [_SHARED])
    before = pair_page_ids(alice_pair)
    notion.faults(
        {
            "member_id": "alice",
            "method": "GET",
            "status": 429,
            "retry_after_s": 120,
            "count": None,
        }
    )

    limited = search(mock_llm, alice, "lighthouse zephyrine")
    assert normalize_id(_SHARED) not in limited.page_ids
    assert "UNKNOWN" in limited.reasons()
    assert pair_page_ids(alice_pair) == before

    # The connection is paused until Retry-After ends: no more calls.
    calls = notion.stats("alice")["total"]
    paused = search(mock_llm, alice, "lighthouse zephyrine")
    assert normalize_id(_SHARED) not in paused.page_ids
    assert notion.stats("alice")["total"] == calls
    notion.clear_faults()


def test_revoked_token_shows_reconnect_and_a_new_sign_in_heals_it(
    notion: MockNotion, template: NotionTemplate, mock_llm: MockLLMScript
) -> None:
    """Scenario 7."""
    alice, alice_pair = _reader(notion, template, "alice", [_SHARED])
    pages = pair_page_ids(alice_pair)
    attempts = successful_attempts(template.content_pair_id)

    notion.revoke(notion.member_token("alice"))
    refused = search(mock_llm, alice, "lighthouse zephyrine")
    assert normalize_id(_SHARED) not in refused.page_ids
    assert "CREDENTIAL_ERROR" in refused.reasons()
    poll(
        lambda: member_template_state(template.template_id, alice),
        lambda state: state == "needs_reconnect",
        "Alice's template does not show Reconnect",
    )

    finish_sign_in(
        notion, alice, start_reconnect(template.template_id, alice), "alice", [_SHARED]
    )
    poll(
        lambda: member_template_state(template.template_id, alice),
        lambda state: state == "connected",
        "A new sign-in did not heal Alice's template",
    )
    assert pair_page_ids(alice_pair) == pages
    assert successful_attempts(template.content_pair_id) == attempts
    assert (
        normalize_id(_SHARED)
        in search(mock_llm, alice, "lighthouse zephyrine").page_ids
    )


def test_listing_cost(admin_user: DATestUser, mock_notion_url: str) -> None:
    """Scenario 11: a listing makes about one search call per 100 pages and
    no block-children call. 910 pages (not the plan's 5,000), so the content
    pair's first index fits the test's wait."""
    notion = MockNotion(mock_notion_url)
    notion.reset()
    summary = notion.generate(
        seed=7,
        members=1,
        top_pages=10,
        depth=2,
        children_per_page=9,
        databases=0,
        paragraphs_per_page=1,
        access_level="full",
    )
    top = [
        obj["id"]
        for obj in summary["objects"]
        if obj["kind"] == "page" and obj["parent_id"] is None
    ]
    pages = sum(1 for obj in summary["objects"] if obj["kind"] == "page")
    notion.admin_connection(top)

    with ssrf_protection_disabled(admin_user):
        integration_id = create_notion_integration(admin_user, notion.url)
        template = create_notion_template(admin_user, integration_id)
        user = UserManager.create(name="pi_notion_cost")
        pair_id = sign_in_and_connect(notion, template, user, "member-0", top)
        wait_for_successful_attempts(pair_id, 1)

        by_route = notion.stats("member-0")["by_route"]
        searches = by_route.get("POST /v1/search", 0)
        assert searches <= pages // 100 + 5, by_route
        assert "GET /v1/blocks/{block_id}/children" not in by_route
        assert len(pair_page_ids(pair_id)) == pages
