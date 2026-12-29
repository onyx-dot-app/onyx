"""Module A: the admin sets up a Drive template, and users sign in to
Google through Onyx's real OAuth routes (against the mock Drive server),
connect, sign in again, and keep working when the token endpoint fails."""

import os
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import pytest
from sqlalchemy import select

from onyx.db.connector_credential_pair import get_connector_credential_pair_from_id
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccessType, ConnectorCredentialPairStatus, IndexingStatus
from onyx.db.models import IndexAttempt
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.index_attempt import IndexAttemptManager
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.managers.user_group import UserGroupManager
from tests.integration.common_utils.personal_index_e2e import (
    DRIVE,
    DRIVE_READONLY,
    GOOGLE_AUTHORIZATION_URL,
    MOCK_CLIENT_ID,
    SCOPE_PREFIX,
    MockDrive,
    connect_with_sign_in,
    connection_row,
    create_drive_integration,
    create_drive_template,
    member_template,
    member_templates,
    oauth_callback,
    pair_credential_id,
    pair_files,
    plugin_sign_in,
    poll,
    search,
    sign_in,
    start_connect,
    user_pair_ids,
    wait_for_index,
    wait_for_metadata_sync,
)
from tests.integration.common_utils.test_models import DATestCCPair, DATestUser

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("RUN_EE_TESTS", "").lower() != "true",
        reason="The personal index is enterprise only",
    ),
    pytest.mark.usefixtures("loopback_oauth"),
]

_DRIVE_FILE = SCOPE_PREFIX + "drive.file"
_ALICE_DRIVE = "user1@onyx-mock.test"
_BOB_DRIVE = "user2@onyx-mock.test"
_CAROL_DRIVE = "user3@onyx-mock.test"
_THIRTY_DAYS_S = 30 * 24 * 3600


def _user(name: str) -> DATestUser:
    return UserManager.create(name=f"pi_e2e_{name}_{uuid4().hex[:6]}")


def _connected_reader(
    admin: DATestUser,
    template_id: int,
    drive: MockDrive,
    name: str,
    email: str,
) -> tuple[DATestUser, int]:
    user = _user(name)
    pair_id = connect_with_sign_in(user, template_id, drive, email)
    wait_for_index(pair_id, admin)
    wait_for_metadata_sync(pair_id)
    return user, pair_id


def _pair_status(pair_id: int) -> ConnectorCredentialPairStatus:
    with get_session_with_current_tenant() as db_session:
        pair = get_connector_credential_pair_from_id(db_session, pair_id)
        assert pair is not None
        return pair.status


def _attempt_ids(pair_id: int) -> list[int]:
    with get_session_with_current_tenant() as db_session:
        return list(
            db_session.scalars(
                select(IndexAttempt.id).where(
                    IndexAttempt.connector_credential_pair_id == pair_id
                )
            )
        )


def _run_index(pair_id: int, template_id: int, admin: DATestUser) -> int:
    """Requests one index attempt of the pair; returns its attempt ID after
    it ends."""
    pair = DATestCCPair(
        id=pair_id,
        name="",
        connector_id=template_id,
        credential_id=pair_credential_id(pair_id),
        access_type=AccessType.PERSONAL,
        groups=[],
    )
    earlier = _attempt_ids(pair_id)
    assert CCPairManager.run_once(pair, False, admin) == 1
    attempt = IndexAttemptManager.wait_for_index_attempt_start(
        cc_pair_id=pair_id,
        user_performing_action=admin,
        index_attempts_to_ignore=earlier,
    )
    IndexAttemptManager.wait_for_index_attempt_completion(
        index_attempt_id=attempt.id, cc_pair_id=pair_id, user_performing_action=admin
    )
    return attempt.id


def _own_file(drive: MockDrive, email: str, other: str) -> str:
    return min(drive.visible_files(email) - drive.visible_files(other))


def test_admin_setup_and_who_sees_a_template(
    admin_user: DATestUser, drive: MockDrive
) -> None:
    """S01."""
    integration_id = create_drive_integration(admin_user, drive)
    alice = _user("alice")
    erin = _user("erin")
    group = UserGroupManager.create(admin_user, user_ids=[erin.id])

    t1 = create_drive_template(admin_user, integration_id)
    t2 = create_drive_template(
        admin_user,
        integration_id,
        connect_public=False,
        group_ids=[group.id],
        config={"include_my_drives": True, "include_files_shared_with_me": False},
    )
    detail = client.get(
        f"{API_SERVER_URL}/manage/admin/personal-index/templates/{t1}",
        headers=admin_user.headers,
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["prune_freq"] == _THIRTY_DAYS_S

    web = client.post(
        f"{API_SERVER_URL}/manage/admin/personal-index/templates",
        json={
            "name": f"pi-e2e-web-{uuid4().hex[:6]}",
            "source": "web",
            "input_type": "load_state",
            "connector_specific_config": {"base_url": "https://example.com"},
            "integration_id": integration_id,
        },
        headers=admin_user.headers,
    )
    assert 400 <= web.status_code < 500, web.text
    assert web.json().get("detail")

    in_use = client.delete(
        f"{API_SERVER_URL}/admin/integrations/{integration_id}",
        headers=admin_user.headers,
    )
    assert 400 <= in_use.status_code < 500, in_use.text

    assert member_template(alice, t1)["state"] == "not_connected"
    assert t2 not in member_templates(alice)
    assert member_template(erin, t2)["state"] == "not_connected"

    def connect_enabled(enabled: bool) -> None:
        response = client.patch(
            f"{API_SERVER_URL}/manage/admin/personal-index/templates/{t2}/connect-settings",
            json={"connect_enabled": enabled},
            headers=admin_user.headers,
        )
        assert response.status_code == 200, response.text

    connect_enabled(False)
    assert t2 not in member_templates(erin)
    connect_enabled(True)
    assert t2 in member_templates(erin)

    listing = client.get(
        f"{API_SERVER_URL}/manage/admin/personal-index/templates",
        headers=admin_user.headers,
    )
    assert listing.status_code == 200, listing.text
    counts = {t["connector_id"]: t["connected_count"] for t in listing.json()}
    assert counts[t1] == counts[t2] == 0


def test_first_sign_in_from_connect_indexes_only_the_users_files(
    admin_user: DATestUser, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S02."""
    integration_id = create_drive_integration(admin_user, drive)
    template_id = create_drive_template(admin_user, integration_id)
    alice = _user("alice")
    bob = _user("bob")
    assert member_template(alice, template_id)["state"] == "not_connected"

    attempt = start_connect(alice, template_id)
    assert attempt.state == "sign_in_required"
    assert attempt.authorization_url is not None
    query = parse_qs(urlparse(attempt.authorization_url).query)
    assert query["client_id"] == [MOCK_CLIENT_ID]
    assert query["code_challenge_method"] == ["S256"]
    assert DRIVE_READONLY in query["scope"][0].split()
    assert query["access_type"] == ["offline"]

    pair_id = connect_with_sign_in(alice, template_id, drive, _ALICE_DRIVE)
    again = start_connect(alice, template_id)
    assert again.state == "connected"
    assert again.cc_pair_id == pair_id

    wait_for_index(pair_id, admin_user)
    wait_for_metadata_sync(pair_id)
    alice_files = pair_files(pair_id)
    assert set(alice_files) == drive.visible_files(_ALICE_DRIVE)
    template = member_template(alice, template_id)
    assert template["state"] == "connected"
    # docs_indexed is not checked: it reads cc_pair.total_docs_indexed, which
    # no indexing run writes (reported to F4).
    connection = connection_row(integration_id, alice)
    assert connection is not None
    assert connection.status == "connected"
    assert DRIVE_READONLY in (connection.granted_scopes or [])
    assert drive.account_stats(_ALICE_DRIVE)["code_exchanges"] == 1

    alice_only = _own_file(drive, _ALICE_DRIVE, _BOB_DRIVE)
    name = drive.file_name(alice_only)
    assert alice_files[alice_only] in search(mock_llm, alice, name).document_ids
    assert alice_files[alice_only] not in search(mock_llm, bob, name).document_ids
    # Each file was downloaded one time.
    assert all(drive.content_reads(file_id) == 1 for file_id in alice_files)


def test_one_grant_serves_the_plugin_and_the_index(
    admin_user: DATestUser, drive: MockDrive
) -> None:
    """S03: the plugin's drive grant covers the index's drive.readonly."""
    integration_id = create_drive_integration(admin_user, drive, scopes=[DRIVE])
    template_id = create_drive_template(admin_user, integration_id)
    bob = _user("bob")

    response = plugin_sign_in(bob, integration_id, drive, _BOB_DRIVE)
    assert response.status_code == 200, response.text
    attempt = start_connect(bob, template_id)
    assert attempt.state == "connected", attempt
    assert attempt.cc_pair_id is not None
    assert drive.account_stats(_BOB_DRIVE)["code_exchanges"] == 1
    # The sign-in listed the MCP server's tools with the same token.
    assert {"email": _BOB_DRIVE, "method": "tools/list"} in drive.http.get(
        "/_mock/mcp/calls"
    ).json()["calls"]


def test_connect_asks_google_for_the_missing_scope_only(
    admin_user: DATestUser, drive: MockDrive
) -> None:
    """S04: incremental authorization keeps the plugin's scope."""
    integration_id = create_drive_integration(admin_user, drive, scopes=[_DRIVE_FILE])
    template_id = create_drive_template(admin_user, integration_id)
    carol = _user("carol")
    assert plugin_sign_in(carol, integration_id, drive, _CAROL_DRIVE).status_code == 200
    before = connection_row(integration_id, carol)
    assert before is not None and before.granted_scopes == [_DRIVE_FILE]

    attempt = start_connect(carol, template_id)
    assert attempt.state == "sign_in_required"
    assert attempt.authorization_url is not None
    query = parse_qs(urlparse(attempt.authorization_url).query)
    assert query["include_granted_scopes"] == ["true"]
    assert DRIVE_READONLY in query["scope"][0].split()

    response = sign_in(carol, drive, attempt.authorization_url, _CAROL_DRIVE)
    assert response.status_code == 200, response.text
    after = connection_row(integration_id, carol)
    assert after is not None and after.id == before.id
    assert set(after.granted_scopes or []) == {_DRIVE_FILE, DRIVE_READONLY}
    assert len(user_pair_ids(template_id)) == 1
    assert start_connect(carol, template_id).state == "connected"


def test_denied_and_broken_sign_ins_leave_nothing(
    admin_user: DATestUser, drive: MockDrive
) -> None:
    """S05."""
    integration_id = create_drive_integration(admin_user, drive)
    template_id = create_drive_template(admin_user, integration_id)
    dave = _user("dave")
    bob = _user("bob")

    def authorization_url() -> str:
        attempt = start_connect(dave, template_id)
        assert attempt.state == "sign_in_required"
        assert attempt.authorization_url is not None
        return attempt.authorization_url

    denied = oauth_callback(
        dave, drive.authorize(authorization_url(), deny="access_denied")
    )
    assert 400 <= denied.status_code < 500, denied.text
    assert denied.json().get("detail")

    redirect = drive.authorize(authorization_url(), email=_ALICE_DRIVE)
    bad_code = oauth_callback(dave, {**redirect, "code": "not-a-code"})
    # The provider refused the code: Onyx answers Bad Gateway.
    assert bad_code.status_code == 502, bad_code.text
    assert "Sign-in failed" in bad_code.json()["detail"]
    # The failed callback used the state up.
    replay = oauth_callback(dave, redirect)
    assert 400 <= replay.status_code < 500, replay.text

    redirect = drive.authorize(authorization_url(), email=_ALICE_DRIVE)
    other_user = oauth_callback(bob, redirect)
    assert 400 <= other_user.status_code < 500, other_user.text

    assert connection_row(integration_id, dave) is None
    assert connection_row(integration_id, bob) is None
    assert user_pair_ids(template_id) == []
    assert member_template(dave, template_id)["state"] == "not_connected"


def test_unchecked_scope_at_consent_creates_no_pair(
    admin_user: DATestUser, drive: MockDrive
) -> None:
    """S06."""
    integration_id = create_drive_integration(admin_user, drive, scopes=[_DRIVE_FILE])
    template_id = create_drive_template(admin_user, integration_id)
    erin = _user("erin")

    attempt = start_connect(erin, template_id)
    assert attempt.authorization_url is not None
    response = sign_in(
        erin, drive, attempt.authorization_url, _ALICE_DRIVE, grant=[_DRIVE_FILE]
    )
    connection = connection_row(integration_id, erin)
    assert connection is not None, response.text
    assert DRIVE_READONLY not in (connection.granted_scopes or [])
    assert user_pair_ids(template_id) == []
    assert start_connect(erin, template_id).state == "sign_in_required"


def test_refresh_with_rotation_across_processes(
    admin_user: DATestUser, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S07: each use refreshes (lifetime below Onyx's skew), the index runs
    in a worker and the searches in this process at the same time."""
    drive.configure(
        {"oauth": {"access_token_lifetime_s": 60, "rotate_refresh_tokens": True}}
    )
    integration_id = create_drive_integration(admin_user, drive)
    template_id = create_drive_template(admin_user, integration_id)
    alice, alice_pair = _connected_reader(
        admin_user, template_id, drive, "alice", _ALICE_DRIVE
    )
    bob, bob_pair = _connected_reader(admin_user, template_id, drive, "bob", _BOB_DRIVE)
    alice_only = _own_file(drive, _ALICE_DRIVE, _BOB_DRIVE)
    alice_doc = pair_files(alice_pair)[alice_only]
    query = drive.file_name(alice_only)

    with ThreadPoolExecutor(max_workers=4) as pool:
        indexes = [
            pool.submit(_run_index, alice_pair, template_id, admin_user),
            pool.submit(_run_index, bob_pair, template_id, admin_user),
        ]
        searches = [pool.submit(search, mock_llm, alice, query) for _ in range(10)]
        results = [future.result() for future in searches]
        for future in indexes:
            future.result()

    assert all(alice_doc in result.document_ids for result in results)
    assert all("CREDENTIAL_ERROR" not in result.reasons() for result in results)
    for user in (alice, bob):
        row = connection_row(integration_id, user)
        assert row is not None and row.status == "connected"
    for email in (_ALICE_DRIVE, _BOB_DRIVE):
        stats = drive.account_stats(email)
        assert stats["refreshes"] >= 1
        assert stats["refresh_failures"] == 0
        assert stats["rotated_token_reuses"] == 0


def test_revoked_grant_then_reconnect(
    admin_user: DATestUser, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S08."""
    integration_id = create_drive_integration(admin_user, drive)
    template_id = create_drive_template(admin_user, integration_id)
    alice, pair_id = _connected_reader(
        admin_user, template_id, drive, "alice", _ALICE_DRIVE
    )
    files_before = pair_files(pair_id)
    credential_before = pair_credential_id(pair_id)
    alice_only = _own_file(drive, _ALICE_DRIVE, _BOB_DRIVE)
    query = drive.file_name(alice_only)
    reads_before = drive.content_reads(alice_only)

    drive.revoke(_ALICE_DRIVE)
    revoked = search(mock_llm, alice, query)
    assert revoked.document_ids.isdisjoint(files_before.values())
    assert revoked.reasons().count("CREDENTIAL_ERROR") == 1
    attempt_id = _run_index(pair_id, template_id, admin_user)
    attempt = IndexAttemptManager.get_index_attempt_by_id(
        index_attempt_id=attempt_id,
        cc_pair_id=pair_id,
        user_performing_action=admin_user,
    )
    assert attempt.status is not IndexingStatus.SUCCESS
    assert pair_files(pair_id) == files_before
    # Only the system sets INVALID; a new sign-in sets it back to ACTIVE.
    assert _pair_status(pair_id) == ConnectorCredentialPairStatus.INVALID

    reconnect = start_connect(alice, template_id)
    assert reconnect.state == "sign_in_required"
    assert reconnect.authorization_url is not None
    response = sign_in(alice, drive, reconnect.authorization_url, _ALICE_DRIVE)
    assert response.status_code == 200, response.text
    assert member_template(alice, template_id)["cc_pair_id"] == pair_id
    assert _pair_status(pair_id) == ConnectorCredentialPairStatus.ACTIVE
    assert pair_credential_id(pair_id) == credential_before
    poll(
        lambda: member_template(alice, template_id)["state"],
        lambda state: state != "needs_reconnect",
        "The pair still needs a reconnect after the new sign-in",
    )
    found = search(mock_llm, alice, query)
    assert files_before[alice_only] in found.document_ids
    assert found.notices == []
    assert drive.content_reads(alice_only) == reads_before


def test_revoked_grant_shows_reconnect(
    admin_user: DATestUser, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S08: the state after one failed search and one failed attempt."""
    integration_id = create_drive_integration(admin_user, drive)
    template_id = create_drive_template(admin_user, integration_id)
    alice, pair_id = _connected_reader(
        admin_user, template_id, drive, "alice", _ALICE_DRIVE
    )
    drive.revoke(_ALICE_DRIVE)
    alice_only = _own_file(drive, _ALICE_DRIVE, _BOB_DRIVE)
    search(mock_llm, alice, drive.file_name(alice_only))
    _run_index(pair_id, template_id, admin_user)

    assert _pair_status(pair_id) == ConnectorCredentialPairStatus.INVALID
    assert member_template(alice, template_id)["state"] == "needs_reconnect"
    assert start_connect(alice, template_id).state == "sign_in_required"


def test_admin_pause_survives_a_new_sign_in(
    admin_user: DATestUser, drive: MockDrive
) -> None:
    """S08: an admin pause stays after a new sign-in. A sign-in sets only
    the INVALID status, which the system sets, back to ACTIVE."""
    integration_id = create_drive_integration(admin_user, drive)
    template_id = create_drive_template(admin_user, integration_id)
    alice, pair_id = _connected_reader(
        admin_user, template_id, drive, "alice", _ALICE_DRIVE
    )
    pair = DATestCCPair(
        id=pair_id,
        name="",
        connector_id=template_id,
        credential_id=pair_credential_id(pair_id),
        access_type=AccessType.PERSONAL,
        groups=[],
    )
    CCPairManager.pause_cc_pair(pair, admin_user)
    assert _pair_status(pair_id) == ConnectorCredentialPairStatus.PAUSED

    reconnect = start_connect(alice, template_id)
    if reconnect.state == "sign_in_required":
        assert reconnect.authorization_url is not None
        response = sign_in(alice, drive, reconnect.authorization_url, _ALICE_DRIVE)
    else:
        response = plugin_sign_in(alice, integration_id, drive, _ALICE_DRIVE)
    assert response.status_code == 200, response.text
    assert _pair_status(pair_id) == ConnectorCredentialPairStatus.PAUSED


def test_token_endpoint_down_is_not_a_reconnect(
    admin_user: DATestUser, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S09."""
    drive.configure({"oauth": {"access_token_lifetime_s": 60}})
    integration_id = create_drive_integration(admin_user, drive)
    template_id = create_drive_template(admin_user, integration_id)
    alice, pair_id = _connected_reader(
        admin_user, template_id, drive, "alice", _ALICE_DRIVE
    )
    alice_only = _own_file(drive, _ALICE_DRIVE, _BOB_DRIVE)
    document_id = pair_files(pair_id)[alice_only]
    query = drive.file_name(alice_only)
    drive.token_faults(3)

    during = [search(mock_llm, alice, query) for _ in range(2)]
    for result in during:
        assert "REVOKED" not in result.reasons()
        assert document_id in result.document_ids or "CREDENTIAL_ERROR" in (
            result.reasons()
        )
    row = connection_row(integration_id, alice)
    assert row is not None and row.status == "connected"
    assert member_template(alice, template_id)["state"] != "needs_reconnect"

    drive.token_faults(0)
    after = search(mock_llm, alice, query)
    assert document_id in after.document_ids
    assert after.notices == []


def test_changed_client_secret_needs_a_new_sign_in(
    admin_user: DATestUser, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S10."""
    integration_id = create_drive_integration(admin_user, drive)
    template_id = create_drive_template(admin_user, integration_id)
    alice, alice_pair = _connected_reader(
        admin_user, template_id, drive, "alice", _ALICE_DRIVE
    )
    carol = _user("carol")
    carol_attempt = start_connect(carol, template_id)
    assert carol_attempt.authorization_url is not None
    carol_redirect = drive.authorize(
        carol_attempt.authorization_url, email=_CAROL_DRIVE
    )

    changed = client.patch(
        f"{API_SERVER_URL}/admin/integrations/{integration_id}",
        json={
            "oauth_client": {
                "provider_mode": "manual",
                "authorization_url": GOOGLE_AUTHORIZATION_URL,
                "token_url": "https://oauth2.googleapis.com/token",
                "scopes": [DRIVE_READONLY],
                "pkce": True,
                "client_id": MOCK_CLIENT_ID,
                "client_secret": "rotated-secret",
            }
        },
        headers=admin_user.headers,
    )
    assert changed.status_code == 200, changed.text

    late = oauth_callback(carol, carol_redirect)
    assert 400 <= late.status_code < 500, late.text
    assert "setting" in late.text.lower()
    row = connection_row(integration_id, alice)
    assert row is not None and row.status != "connected"
    assert member_template(alice, template_id)["state"] == "needs_reconnect"
    alice_only = _own_file(drive, _ALICE_DRIVE, _BOB_DRIVE)
    result = search(mock_llm, alice, drive.file_name(alice_only))
    assert pair_files(alice_pair)[alice_only] not in result.document_ids
