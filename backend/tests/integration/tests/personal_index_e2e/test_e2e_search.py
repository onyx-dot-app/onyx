"""Module B: search and revocation. Three users connect one Drive template
with their own sign-ins; the mock Drive server then changes what each one
can open, and the tests read through the search paths."""

import os
import time
from uuid import uuid4

import pytest
from sqlalchemy import select

from onyx.configs.constants import DocumentSource
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import Document
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.personal_index_e2e import (
    DEFAULT_CORPUS,
    MockDrive,
    World,
    clear_recheck_cache,
    connect_with_sign_in,
    create_drive_integration,
    create_drive_template,
    document_exists,
    member_template,
    pair_exists,
    pair_files,
    poll,
    run_index,
    search,
    start_connect,
    wait_for_index,
    wait_for_metadata_sync,
)
from tests.integration.common_utils.test_models import DATestUser

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("RUN_EE_TESTS", "").lower() != "true",
        reason="The personal index is enterprise only",
    ),
    pytest.mark.usefixtures("loopback_oauth"),
]

_ALICE_DRIVE = "user1@onyx-mock.test"
_BOB_DRIVE = "user2@onyx-mock.test"
_CAROL_DRIVE = "user3@onyx-mock.test"
_RECHECK_BUDGET_S = 1.5
_GET = "drive.files.get"
_SHEET_MIME = "application/vnd.google-apps.spreadsheet"
_TEXT_MIME = "text/plain"


def _shared(drive: MockDrive, *emails: str) -> str:
    common = set.intersection(*(drive.visible_files(email) for email in emails))
    assert common, f"No file is shared by {emails}"
    return min(common)


def _only(drive: MockDrive, email: str, *others: str) -> list[str]:
    own = drive.visible_files(email)
    for other in others:
        own -= drive.visible_files(other)
    assert own, f"{email} has no file of its own"
    return sorted(own)


def _checks(drive: MockDrive, email: str, file_id: str) -> int:
    return sum(
        1 for call in drive.calls(email=email, op=_GET) if call["item_id"] == file_id
    )


def test_shared_file_is_indexed_once_and_each_user_finds_only_their_own(
    world: World, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S11."""
    shared = _shared(drive, _ALICE_DRIVE, _BOB_DRIVE)
    alice_only = _only(drive, _ALICE_DRIVE, _BOB_DRIVE, _CAROL_DRIVE)[0]
    files = {reader.email: pair_files(reader.pair_id) for reader in world.readers()}
    for reader in world.readers():
        assert set(files[reader.email]) == drive.visible_files(reader.email)
    assert files[_ALICE_DRIVE][shared] == files[_BOB_DRIVE][shared]
    assert drive.content_reads(shared) == 1

    dave = UserManager.create(name=f"pi_e2e_dave_{uuid4().hex[:6]}")
    shared_name = drive.file_name(shared)
    alice_name = drive.file_name(alice_only)
    for reader in world.readers():
        found = search(mock_llm, reader.user, shared_name)
        assert found.document_ids <= set(files[reader.email].values())
        own = search(mock_llm, reader.user, alice_name)
        assert (files[_ALICE_DRIVE][alice_only] in own.document_ids) == (
            reader.email == _ALICE_DRIVE
        )
    assert (
        files[_ALICE_DRIVE][shared]
        in search(mock_llm, world.alice.user, shared_name).document_ids
    )
    assert search(mock_llm, dave, shared_name).document_ids == set()


def test_revocation_at_retrieval_removes_only_that_users_row(
    world: World, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S12."""
    shared = _shared(drive, _ALICE_DRIVE, _BOB_DRIVE)
    document_id = pair_files(world.alice.pair_id)[shared]
    query = drive.file_name(shared)
    drive.set_access(_ALICE_DRIVE, [shared], "revoked")

    first = search(mock_llm, world.alice.user, query)
    assert document_id not in first.document_ids
    revoked = [n for n in first.notices if n["reason"] == "REVOKED"]
    assert len(revoked) == 1
    assert revoked[0]["document_count"] == 1
    assert revoked[0]["connector_id"] == world.template_id
    second = search(mock_llm, world.alice.user, query)
    assert document_id not in second.document_ids
    assert "REVOKED" not in second.reasons()

    poll(
        lambda: pair_files(world.alice.pair_id),
        lambda held: shared not in held,
        "The revoke task did not remove the file from Alice's pair",
    )
    # At least one check at search and one by the revoke task before it
    # deletes. One chat search can check a file once per query.
    assert _checks(drive, _ALICE_DRIVE, shared) >= 2
    assert pair_files(world.bob.pair_id)[shared] == document_id
    assert document_id in search(mock_llm, world.bob.user, query).document_ids


def test_last_holder_revoked_deletes_the_document(
    world: World, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S13."""
    alice_only = _only(drive, _ALICE_DRIVE, _BOB_DRIVE, _CAROL_DRIVE)[0]
    document_id = pair_files(world.alice.pair_id)[alice_only]
    drive.set_access(_ALICE_DRIVE, [alice_only], "revoked")
    search(mock_llm, world.alice.user, drive.file_name(alice_only))
    poll(
        lambda: document_exists(document_id),
        lambda exists: not exists,
        "The revoke task did not delete the document of its last holder",
    )
    # The search index no longer returns it to anyone.
    assert (
        document_id
        not in search(
            mock_llm, world.alice.user, drive.file_name(alice_only)
        ).document_ids
    )


def test_revoked_then_granted_again_comes_back_with_the_next_index(
    world: World, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S14 (b). Part (a), Drive says no at search and yes at the revoke
    task's check, is not stable end to end: the number of checks per chat
    search changes with the cache, so the test cannot place the task's
    check."""
    alice_only = _only(drive, _ALICE_DRIVE, _BOB_DRIVE, _CAROL_DRIVE)[0]
    document_id = pair_files(world.alice.pair_id)[alice_only]
    query = drive.file_name(alice_only)
    drive.set_access(_ALICE_DRIVE, [alice_only], "revoked")
    search(mock_llm, world.alice.user, query)
    poll(
        lambda: document_exists(document_id),
        lambda exists: not exists,
        "The revoke task did not delete the document",
    )

    drive.set_access(_ALICE_DRIVE, [alice_only], "granted")
    # A new share does not change the file's modified time, so the next
    # incremental poll does not list it; a full index does.
    run_index(world.alice.pair_id, world.template_id, world.admin, from_beginning=True)
    wait_for_metadata_sync(world.alice.pair_id)
    assert pair_files(world.alice.pair_id)[alice_only] == document_id
    # The index run that gives Alice the row again clears her cached REVOKED
    # answer and her exclusion entry, so the file shows at once.
    shown = search(mock_llm, world.alice.user, query)
    assert document_id in shown.document_ids
    assert shown.notices == []


@pytest.mark.parametrize(
    ("access", "reason"),
    [
        ("unavailable", "UNKNOWN"),
        ("rate_limited", "UNKNOWN"),
        ("slow", "UNKNOWN"),
        ("forbidden_scope", "CREDENTIAL_ERROR"),
    ],
)
def test_source_errors_fail_closed_and_change_nothing(
    world: World,
    drive: MockDrive,
    mock_llm: MockLLMScript,
    access: str,
    reason: str,
) -> None:
    """S15."""
    alice_only = _only(drive, _ALICE_DRIVE, _BOB_DRIVE, _CAROL_DRIVE)[0]
    document_id = pair_files(world.alice.pair_id)[alice_only]
    query = drive.file_name(alice_only)
    drive.set_access(_ALICE_DRIVE, [alice_only], access, delay_ms=3000)

    started = time.monotonic()
    result = search(mock_llm, world.alice.user, query)
    elapsed = time.monotonic() - started
    assert document_id not in result.document_ids
    assert reason in result.reasons()
    assert "REVOKED" not in result.reasons()
    if access == "slow":
        # The whole chat turn, with the re-check budget inside it.
        assert elapsed < _RECHECK_BUDGET_S + 20
    # Nothing is deleted for an error.
    drive.set_access(_ALICE_DRIVE, [alice_only], "granted")
    assert pair_files(world.alice.pair_id)[alice_only] == document_id
    if reason == "CREDENTIAL_ERROR":
        assert member_template(world.alice.user, world.template_id)["state"] in (
            "needs_reconnect",
            "connected",
        )


def test_answers_are_cached(
    world: World, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S16."""
    alice_only = _only(drive, _ALICE_DRIVE, _BOB_DRIVE, _CAROL_DRIVE)[0]
    document_id = pair_files(world.alice.pair_id)[alice_only]
    query = drive.file_name(alice_only)
    clear_recheck_cache()
    drive.http.post("/_mock/calls/reset").raise_for_status()

    assert document_id in search(mock_llm, world.alice.user, query).document_ids
    cold = _checks(drive, _ALICE_DRIVE, alice_only)
    assert cold >= 1
    for _ in range(2):
        assert document_id in search(mock_llm, world.alice.user, query).document_ids
    assert _checks(drive, _ALICE_DRIVE, alice_only) == cold

    assert clear_recheck_cache() >= 1
    assert document_id in search(mock_llm, world.alice.user, query).document_ids
    assert _checks(drive, _ALICE_DRIVE, alice_only) > cold


def test_every_reader_hides_revoked_and_unknown_files(
    world: World, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S19 (chat search, search API, admin search, document chunk routes)."""
    shared = _shared(drive, _ALICE_DRIVE, _BOB_DRIVE)
    unknown = _only(drive, _ALICE_DRIVE, _BOB_DRIVE, _CAROL_DRIVE)[0]
    files = pair_files(world.alice.pair_id)
    drive.set_access(_ALICE_DRIVE, [shared], "revoked")
    drive.set_access(_ALICE_DRIVE, [unknown], "unavailable")
    hidden = {files[shared], files[unknown]}
    user = world.alice.user

    for file_id in (shared, unknown):
        query = drive.file_name(file_id)
        assert hidden.isdisjoint(search(mock_llm, user, query).document_ids)
        response = client.post(
            f"{API_SERVER_URL}/search/send-search-message",
            json={"search_query": query},
            headers=user.headers,
        )
        assert response.status_code == 200, response.text
        found = {d["document_id"] for d in response.json().get("search_docs", [])}
        assert hidden.isdisjoint(found), found

    for document_id in hidden:
        for path, params in (
            ("/document/chunk-info", {"document_id": document_id, "chunk_id": 0}),
            ("/document/document-size-info", {"document_id": document_id}),
        ):
            response = client.get(
                f"{API_SERVER_URL}{path}", params=params, headers=user.headers
            )
            assert response.status_code in (400, 403, 404), (path, response.text)

    admin = client.post(
        f"{API_SERVER_URL}/admin/search",
        json={
            "query": drive.file_name(shared),
            "filters": {"source_type": [DocumentSource.GOOGLE_DRIVE.value]},
        },
        headers=world.admin.headers,
    )
    assert admin.status_code == 200, admin.text
    admin_docs = {d["document_id"] for d in admin.json()["documents"]}
    # Admin search shows no document that only user pairs hold, revoked or
    # not.
    assert admin_docs.isdisjoint(files.values())


def test_notices_carry_counts_only(
    world: World, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S20."""
    own = _only(drive, _ALICE_DRIVE, _BOB_DRIVE, _CAROL_DRIVE)
    everything = sorted(drive.visible_files(_ALICE_DRIVE))
    drive.set_access(
        _ALICE_DRIVE, [f for f in everything if f not in own[:1]], "revoked"
    )
    drive.set_access(_ALICE_DRIVE, own[:1], "unavailable")
    result = search(mock_llm, world.alice.user, "file")
    reasons = result.reasons()
    assert len(reasons) == len(set(reasons))
    names = {drive.file_name(f) for f in everything}
    for notice in result.notices:
        text = str(notice)
        assert not any(name in text for name in names), notice
        assert "http" not in text


def test_one_user_on_two_templates(
    admin_user: DATestUser, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S18: one sign-in serves two templates; hiding one leaves it out of
    search with no source call; stopping one keeps the other and the
    sign-in."""
    integration_id = create_drive_integration(admin_user, drive)
    my_drive = create_drive_template(
        admin_user,
        integration_id,
        config={
            "include_my_drives": True,
            "include_files_shared_with_me": False,
            "include_shared_drives": False,
        },
    )
    shared_with_me = create_drive_template(
        admin_user,
        integration_id,
        config={
            "include_my_drives": False,
            "include_files_shared_with_me": True,
            "include_shared_drives": False,
        },
    )
    erin = UserManager.create(name=f"pi_e2e_erin_{uuid4().hex[:6]}")
    mine = connect_with_sign_in(erin, my_drive, drive, _ALICE_DRIVE)
    attempt = start_connect(erin, shared_with_me)
    assert attempt.state == "connected", attempt
    assert attempt.cc_pair_id is not None
    shared = attempt.cc_pair_id
    for pair_id in (mine, shared):
        wait_for_index(pair_id, admin_user)
        wait_for_metadata_sync(pair_id)
    shared_files = pair_files(shared)
    own_files = pair_files(mine)
    only_shared = sorted(set(shared_files) - set(own_files))
    assert only_shared and own_files

    response = client.post(
        f"{API_SERVER_URL}/personal-index/templates/{shared_with_me}/hidden",
        json={"hidden": True},
        headers=erin.headers,
    )
    assert response.status_code == 200, response.text
    drive.http.post("/_mock/calls/reset").raise_for_status()
    hidden_file = only_shared[0]
    result = search(mock_llm, erin, drive.file_name(hidden_file))
    assert shared_files[hidden_file] not in result.document_ids
    assert result.notices == []
    assert _checks(drive, _ALICE_DRIVE, hidden_file) == 0
    own_file = min(own_files)
    assert (
        own_files[own_file]
        in search(mock_llm, erin, drive.file_name(own_file)).document_ids
    )

    response = client.delete(
        f"{API_SERVER_URL}/personal-index/templates/{shared_with_me}/connection",
        headers=erin.headers,
    )
    assert response.status_code == 204, response.text
    poll(
        lambda: pair_exists(shared),
        lambda exists: not exists,
        "The stopped pair was not deleted",
    )
    assert pair_exists(mine)
    assert set(pair_files(mine)) == set(own_files)
    assert member_template(erin, shared_with_me)["state"] == "not_connected"
    assert member_template(erin, my_drive)["state"] == "connected"


def _stored_file_ids(document_ids: list[str]) -> dict[str, str]:
    """The stored file of each document that has one, to the document ID."""
    with get_session_with_current_tenant() as db_session:
        rows = db_session.execute(
            select(Document.id, Document.file_id).where(
                Document.id.in_(document_ids), Document.file_id.is_not(None)
            )
        ).all()
    return {str(file_id): document_id for document_id, file_id in rows}


def _open_stored_file(user: DATestUser, file_id: str) -> int:
    return client.get(
        f"{API_SERVER_URL}/chat/file/{file_id}", headers=user.headers
    ).status_code


def test_revoked_user_cannot_open_the_stored_file(
    admin_user: DATestUser, drive: MockDrive
) -> None:
    """S46: a stored file (a spreadsheet that indexing kept) of a personal
    document opens through GET /chat/file only after the re-check. When the
    source revokes the user's access, the file no longer opens for them."""
    drive.regenerate(
        {**DEFAULT_CORPUS, "mime_weights": {_SHEET_MIME: 1.0, _TEXT_MIME: 1.0}}
    )
    integration_id = create_drive_integration(admin_user, drive)
    template_id = create_drive_template(admin_user, integration_id)
    alice = UserManager.create(name=f"pi_e2e_alice_{uuid4().hex[:6]}")
    bob = UserManager.create(name=f"pi_e2e_bob_{uuid4().hex[:6]}")
    alice_pair = connect_with_sign_in(alice, template_id, drive, _ALICE_DRIVE)
    wait_for_index(alice_pair, admin_user)
    bob_pair = connect_with_sign_in(bob, template_id, drive, _BOB_DRIVE)
    wait_for_index(bob_pair, admin_user)

    alice_files = pair_files(alice_pair)
    alice_only = set(_only(drive, _ALICE_DRIVE, _BOB_DRIVE))
    stored = _stored_file_ids(
        [doc_id for file_id, doc_id in alice_files.items() if file_id in alice_only]
    )
    assert stored, "No document of Alice's own files has a stored file"
    stored_file_id, document_id = min(stored.items())
    drive_file = next(f for f, d in alice_files.items() if d == document_id)

    assert _open_stored_file(alice, stored_file_id) == 200
    assert _open_stored_file(bob, stored_file_id) == 404

    drive.set_access(_ALICE_DRIVE, [drive_file], "revoked")
    clear_recheck_cache()
    assert _open_stored_file(alice, stored_file_id) == 404
