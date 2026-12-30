"""Module E: a template with an admin content credential, on the mock
connector. The content pair fetches each document one time and grants no
one; each user pair only lists document IDs with the user's token. Before a
user's first listing, search checks the content pair's documents with the
user's token (the window)."""

import os
from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ConfigDict

from ee.onyx.personal_index.exclusion import get_excluded_documents
from onyx.configs.constants import DocumentSource
from onyx.db.enums import AccessType
from shared_configs.contextvars import get_current_tenant_id
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.credential import CredentialManager
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.personal_index import (
    connect_user,
    create_oauth_integration,
    create_user_connection,
    user_token,
)
from tests.integration.common_utils.personal_index_e2e import (
    clear_recheck_cache,
    document_exists,
    member_template,
    pair_document_ids,
    pair_exists,
    poll,
    prune,
    refresh_search_index,
    run_index,
    search,
    wait_for_index,
    wait_for_metadata_sync,
)
from tests.integration.common_utils.personal_index_e2e_source import (
    MockSource,
    make_document,
)
from tests.integration.common_utils.test_models import DATestUser

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_EE_TESTS", "").lower() != "true",
    reason="The personal index is enterprise only",
)

_TEMPLATES = f"{API_SERVER_URL}/manage/admin/personal-index/templates"
_MOCK = DocumentSource.MOCK_CONNECTOR
_DOCS = 40
_TOPIC = "quillfeather"


class _Content(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    admin: DATestUser
    integration_id: int
    template_id: int
    content_pair_id: int
    doc_ids: list[str]


def _doc_id(index: int) -> str:
    return f"pi-e2e-content-{index:02d}"


@pytest.fixture
def content(admin_user: DATestUser, mock_source: MockSource) -> Iterator[_Content]:
    """The template with its content pair indexed: 40 documents, each about
    the same topic, so one query finds many."""
    doc_ids = [_doc_id(i) for i in range(_DOCS)]
    mock_source.set_admin_documents(
        [
            make_document(doc_id, f"{_TOPIC} report number {doc_id}")
            for doc_id in doc_ids
        ]
    )
    credential = CredentialManager.create(
        admin_user, credential_json={}, source=_MOCK, name="pi-e2e-content"
    )
    integration_id = create_oauth_integration(admin_user)
    response = client.post(
        _TEMPLATES,
        json={
            "name": f"pi-e2e-content-{uuid4().hex[:8]}",
            "source": _MOCK.value,
            "input_type": "poll",
            "connector_specific_config": {
                "mock_server_host": mock_source.host,
                "mock_server_port": mock_source.port,
            },
            "integration_id": integration_id,
            "connect_public": True,
            "content_credential_id": credential.id,
        },
        headers=admin_user.headers,
    )
    assert response.status_code == 200, response.text
    template_id = int(response.json()["connector_id"])
    detail = client.get(f"{_TEMPLATES}/{template_id}", headers=admin_user.headers)
    assert detail.status_code == 200, detail.text
    content_pair = detail.json()["content_pair"]
    assert content_pair is not None
    content_pair_id = int(content_pair["cc_pair_id"])
    wait_for_index(content_pair_id, admin_user)
    refresh_search_index()
    yield _Content(
        admin=admin_user,
        integration_id=integration_id,
        template_id=template_id,
        content_pair_id=content_pair_id,
        doc_ids=doc_ids,
    )


def _reader(content: _Content, name: str) -> DATestUser:
    user = UserManager.create(name=f"pi_e2e_{name}_{uuid4().hex[:6]}")
    create_user_connection(content.integration_id, user)
    return user


def test_content_pair_grants_no_one(
    content: _Content, mock_source: MockSource, mock_llm: MockLLMScript
) -> None:
    """S33."""
    alice = _reader(content, "alice")
    assert search(mock_llm, alice, _TOPIC, _MOCK).document_ids == set()
    assert search(mock_llm, content.admin, _TOPIC, _MOCK).document_ids == set()
    # Each document was fetched one time, by the admin path.
    fetches = mock_source.content_fetches()
    assert {doc_id: fetches.get(doc_id) for doc_id in content.doc_ids} == (
        dict.fromkeys(content.doc_ids, 1)
    )
    listing = client.get(_TEMPLATES, headers=content.admin.headers)
    summary = next(
        t for t in listing.json() if t["connector_id"] == content.template_id
    )
    assert summary["connected_count"] == 0


def test_window_then_listing(
    content: _Content, mock_source: MockSource, mock_llm: MockLLMScript
) -> None:
    """S34: before the first listing, the content pair's documents are
    checked with the user's token; after it, only the listed ones are
    candidates."""
    alice = _reader(content, "alice")
    token = user_token(alice)
    mine = content.doc_ids[:10]
    mock_source.set_listing(token, mine, hold=True)
    mock_source.set_access(token, dict.fromkeys(mine, "GRANTED"), default="REVOKED")
    pair_id = connect_user(content.template_id, alice)

    window = search(mock_llm, alice, _TOPIC, _MOCK)
    checked = set(mock_source.checked_ids(token))
    assert checked, "The window search checked nothing with Alice's token"
    assert window.document_ids <= set(mine)
    assert window.document_ids == checked & set(mine)
    # A window target gives no notice of its own (notices.py); the window
    # gives FIRST_LISTING. Refused candidates go to the exclusion set, and
    # the content pair keeps them: no revoke task runs for a window target.
    assert window.reasons() == ["FIRST_LISTING"]
    refused = checked - set(mine)
    assert refused, "No candidate outside Alice's listing was checked"
    excluded = set(get_excluded_documents(get_current_tenant_id(), UUID(alice.id)))
    assert refused <= excluded
    content_docs = pair_document_ids(content.content_pair_id)
    assert refused <= content_docs
    assert pair_exists(pair_id)

    mock_source.release(token)
    wait_for_index(pair_id, content.admin)
    poll(
        lambda: member_template(alice, content.template_id)["state"],
        lambda state: state == "connected",
        "Alice's first listing did not finish",
    )
    wait_for_metadata_sync(pair_id)
    calls_before = len(mock_source.checked_ids(token))
    after = search(mock_llm, alice, _TOPIC, _MOCK)
    assert after.document_ids
    assert after.document_ids <= set(mine)
    new_checks = mock_source.checked_ids(token)[calls_before:]
    assert set(new_checks) <= set(mine)
    # The user pair downloaded nothing.
    assert mock_source.content_fetches(token) == {}


def test_failed_listing_keeps_the_window(
    content: _Content, mock_source: MockSource, mock_llm: MockLLMScript
) -> None:
    """S35."""
    bob = _reader(content, "bob")
    token = user_token(bob)
    mock_source.set_listing(token, content.doc_ids[:5], fail=True)
    mock_source.set_access(token, {}, default="GRANTED")
    pair_id = connect_user(content.template_id, bob)
    assert pair_exists(pair_id)
    poll(
        lambda: mock_source.listing_calls(token),
        lambda calls: calls >= 1,
        "Bob's listing never ran",
    )
    assert member_template(bob, content.template_id)["state"] != "connected"
    result = search(mock_llm, bob, _TOPIC, _MOCK)
    # Still in the window: the content pair's documents are checked.
    assert mock_source.checked_ids(token)
    assert result.document_ids


def _listed(
    content: _Content, mock_source: MockSource, name: str, ids: list[str]
) -> tuple[DATestUser, int]:
    """A user past the window: connected, with the first listing done."""
    user = _reader(content, name)
    token = user_token(user)
    mock_source.set_listing(token, ids)
    mock_source.set_access(token, {}, default="GRANTED")
    pair_id = connect_user(content.template_id, user)
    wait_for_index(pair_id, content.admin)
    poll(
        lambda: member_template(user, content.template_id)["state"],
        lambda state: state == "connected",
        f"The first listing of {name} did not finish",
    )
    wait_for_metadata_sync(pair_id)
    return user, pair_id


def test_new_and_lost_access_after_the_first_listing(
    content: _Content, mock_source: MockSource, mock_llm: MockLLMScript
) -> None:
    """S36."""
    alice, pair_id = _listed(content, mock_source, "alice", content.doc_ids[:4])
    token = user_token(alice)
    new = content.doc_ids[30:32]

    assert new[0] not in search(mock_llm, alice, new[0], _MOCK).document_ids
    mock_source.set_listing(token, content.doc_ids[:4] + new)
    run_index(pair_id, content.template_id, content.admin)
    wait_for_metadata_sync(pair_id)
    assert set(new) <= pair_document_ids(pair_id)
    assert new[0] in search(mock_llm, alice, new[0], _MOCK).document_ids

    mock_source.set_access(token, {new[0]: "REVOKED"})
    clear_recheck_cache()
    lost = search(mock_llm, alice, new[0], _MOCK)
    assert new[0] not in lost.document_ids
    assert "REVOKED" in lost.reasons()
    poll(
        lambda: pair_document_ids(pair_id),
        lambda held: new[0] not in held,
        "The revoke task did not remove the document from Alice's pair",
    )
    assert new[0] in pair_document_ids(content.content_pair_id)

    bob, _ = _listed(content, mock_source, "bob", [new[0]])
    assert new[0] in search(mock_llm, bob, new[0], _MOCK).document_ids


def test_content_pair_prune_deletes_what_user_pairs_hold(
    content: _Content, mock_source: MockSource
) -> None:
    """S37: the content pair owns the content. A document that its source
    no longer lists is deleted, although user pairs list it."""
    gone = content.doc_ids[0]
    _, alice_pair = _listed(content, mock_source, "alice", content.doc_ids[:3])
    _, bob_pair = _listed(content, mock_source, "bob", content.doc_ids[:2])
    assert gone in pair_document_ids(alice_pair) & pair_document_ids(bob_pair)

    # The content pair prunes through the admin listing (the empty token).
    # Each run of the mock connector reads the admin documents once.
    kept = content.doc_ids[1:]
    mock_source.set_admin_documents(
        [make_document(doc_id, f"{_TOPIC} report number {doc_id}") for doc_id in kept]
    )
    mock_source.set_listing("", kept)
    prune(
        content.content_pair_id,
        content.template_id,
        content.admin,
        access_type=AccessType.PRIVATE,
    )
    poll(
        lambda: document_exists(gone),
        lambda exists: not exists,
        "The content-pair prune did not delete the document",
    )
    assert gone not in pair_document_ids(alice_pair)
    assert gone not in pair_document_ids(bob_pair)
    assert content.doc_ids[1] in pair_document_ids(alice_pair)


def test_user_who_can_open_little(
    content: _Content, mock_source: MockSource, mock_llm: MockLLMScript
) -> None:
    """S38: in the window, each search excludes more of the documents that
    the user cannot open, and tells nothing about them."""
    carol = _reader(content, "carol")
    token = user_token(carol)
    mine = content.doc_ids[0]
    mock_source.set_listing(token, [mine], hold=True)
    mock_source.set_access(token, {mine: "GRANTED"}, default="REVOKED")
    connect_user(content.template_id, carol)

    def excluded() -> set[str]:
        return set(get_excluded_documents(get_current_tenant_id(), UUID(carol.id)))

    sizes: list[int] = []
    for query in (
        _TOPIC,
        f"{_TOPIC} report",
        "report number",
        f"{_TOPIC} number",
        "pi-e2e-content",
    ):
        before = excluded()
        checked_before = len(mock_source.checked_ids(token))
        result = search(mock_llm, carol, query, _MOCK)
        assert result.document_ids <= {mine}
        assert result.reasons() == ["FIRST_LISTING"]
        assert all(notice["document_count"] is None for notice in result.notices)
        # An excluded document is not asked about again.
        asked = set(mock_source.checked_ids(token)[checked_before:])
        assert not asked & before
        sizes.append(len(excluded()))
    assert sizes == sorted(sizes)
    assert 0 < sizes[-1] <= len(content.doc_ids) - 1
    # No revoke task for a window target: the content pair keeps them all.
    assert pair_document_ids(content.content_pair_id) == set(content.doc_ids)
    mock_source.release(token)
