"""Module F: "Check access when searching" on a SYNC Google Drive connector.
The connector indexes the mock Workspace with its service account and syncs
each file's permissions; a search then confirms each synced grant with the
user's own sign-in on the connector's integration.

The mock Workspace gets the domain of the Onyx test users, so a synced
email is an Onyx user."""

import os
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict

from onyx.db.connector_credential_pair import get_connector_credential_pair_from_id
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccessType
from onyx.db.models import Document
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.personal_index_e2e import (
    DEFAULT_CORPUS,
    MockDrive,
    clear_recheck_cache,
    create_drive_integration,
    create_drive_sync_pair,
    pair_credential_id,
    pair_files,
    plugin_sign_in,
    poll,
    search,
)
from tests.integration.common_utils.test_models import DATestCCPair, DATestUser

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("RUN_EE_TESTS", "").lower() != "true",
        reason="The personal index is enterprise only",
    ),
    pytest.mark.usefixtures("loopback_oauth"),
]

_DOMAIN = "example.com"
_ALICE = f"user1@{_DOMAIN}"
_DAVE = f"user4@{_DOMAIN}"
_GET = "drive.files.get"


class _Sync(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    admin: DATestUser
    integration_id: int
    connector_id: int
    pair_id: int
    alice: DATestUser
    dave: DATestUser


@pytest.fixture
def sync(admin_user: DATestUser, drive: MockDrive) -> Iterator[_Sync]:
    """Connector S with the check on integration I. Alice signed in to I;
    dave did not."""
    drive.regenerate({**DEFAULT_CORPUS, "domain": _DOMAIN})
    integration_id = create_drive_integration(admin_user, drive)
    alice = UserManager.create(name=f"pi_e2e_alice_{uuid4().hex[:6]}", email=_ALICE)
    dave = UserManager.create(name=f"pi_e2e_dave_{uuid4().hex[:6]}", email=_DAVE)
    signed_in = plugin_sign_in(alice, integration_id, drive, _ALICE)
    assert signed_in.status_code == 200, signed_in.text
    connector_id, pair_id = create_drive_sync_pair(
        admin_user, drive, integration_id, search_time_check=True
    )
    drive.http.post("/_mock/calls/reset").raise_for_status()
    yield _Sync(
        admin=admin_user,
        integration_id=integration_id,
        connector_id=connector_id,
        pair_id=pair_id,
        alice=alice,
        dave=dave,
    )


def _named_shares(drive: MockDrive, *emails: str) -> list[str]:
    """Files that name each user in a user permission and that no domain
    or anyone permission opens, so the synced grant is the email."""
    found = []
    for file_id in set.intersection(*(drive.visible_files(e) for e in emails)):
        file = drive.file(file_id)
        assert file is not None
        permissions = file["permissions"]
        named = {p["email_address"] for p in permissions if p["type"] == "user"}
        if set(emails) <= named and all(
            p["type"] in ("user", "group") for p in permissions
        ):
            found.append(file_id)
    return sorted(found)


def _signed_in_checks(drive: MockDrive, email: str, file_id: str) -> int:
    return sum(
        1
        for call in drive.calls(email=email, op=_GET)
        if call["item_id"] == file_id and call["signed_in"]
    )


def _synced_emails(document_id: str) -> set[str]:
    with get_session_with_current_tenant() as db_session:
        document = db_session.get(Document, document_id)
        assert document is not None, document_id
        return set(document.external_user_emails or [])


def test_checked_synced_grants(
    sync: _Sync, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S39."""
    shared = _named_shares(drive, _ALICE, _DAVE)
    assert shared, "No file names both Alice and Dave"
    file_id = shared[0]
    document_id = pair_files(sync.pair_id)[file_id]
    assert {_ALICE, _DAVE} <= _synced_emails(document_id)
    name = drive.file_name(file_id)

    alice = search(mock_llm, sync.alice, name)
    assert document_id in alice.document_ids
    assert _signed_in_checks(drive, _ALICE, file_id) >= 1

    dave = search(mock_llm, sync.dave, name)
    assert document_id not in dave.document_ids
    assert "NOT_CONNECTED" in dave.reasons()
    assert not any(call["signed_in"] for call in drive.calls(email=_DAVE))


def test_synced_revocation(
    sync: _Sync, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S40."""
    shares = [
        f
        for f in _named_shares(drive, _ALICE)
        if (file := drive.file(f)) is not None and file.get("owner") != _ALICE
    ]
    assert shares, "No file is shared with Alice by name"
    file_id = shares[0]
    document_id = pair_files(sync.pair_id)[file_id]
    assert _ALICE in _synced_emails(document_id)
    name = drive.file_name(file_id)

    drive.set_access(_ALICE, [file_id], "revoked")
    result = search(mock_llm, sync.alice, name)
    assert document_id not in result.document_ids
    assert "REVOKED" in result.reasons()
    poll(
        lambda: _synced_emails(document_id),
        lambda emails: _ALICE not in emails,
        "The revoke task did not remove Alice's email from the synced grant",
    )

    pair = DATestCCPair(
        id=sync.pair_id,
        name="",
        connector_id=sync.connector_id,
        credential_id=pair_credential_id(sync.pair_id),
        access_type=AccessType.SYNC,
        groups=[],
    )
    after = datetime.now(timezone.utc)
    CCPairManager.sync(pair, sync.admin)
    CCPairManager.wait_for_sync(
        pair,
        after,
        sync.admin,
        should_wait_for_group_sync=False,
        should_wait_for_index_sync=False,
    )
    assert _ALICE not in _synced_emails(document_id)
    clear_recheck_cache(include_exclusions=True)
    assert document_id not in search(mock_llm, sync.alice, name).document_ids


def test_unchecked_pair_wins(
    sync: _Sync, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S41: a file that a SYNC pair without the check also grants is kept
    with no source call."""
    _, plain_pair = create_drive_sync_pair(
        sync.admin, drive, sync.integration_id, search_time_check=False
    )
    shares = _named_shares(drive, _ALICE)
    assert shares
    file_id = shares[0]
    document_id = pair_files(sync.pair_id)[file_id]
    assert pair_files(plain_pair)[file_id] == document_id
    drive.http.post("/_mock/calls/reset").raise_for_status()

    result = search(mock_llm, sync.alice, drive.file_name(file_id))
    assert document_id in result.document_ids
    assert _signed_in_checks(drive, _ALICE, file_id) == 0


def _proposal(pair_id: int, **changes: Any) -> dict[str, Any]:
    """The pair's current state as an edit proposal, with ``changes``."""
    with get_session_with_current_tenant() as db_session:
        pair = get_connector_credential_pair_from_id(db_session, pair_id)
        assert pair is not None
        connector = pair.connector
        proposal: dict[str, Any] = {
            "name": connector.name,
            "connector_specific_config": connector.connector_specific_config,
            "access_type": pair.access_type.value,
            "credential_id": pair.credential_id,
            "refresh_freq": connector.refresh_freq,
            "prune_freq": connector.prune_freq,
            "check_freq": connector.check_freq,
            "search_time_check": connector.search_time_check,
            "integration_id": connector.integration_id,
        }
    return {**proposal, **changes}


def _plan_and_apply(admin: DATestUser, pair_id: int, **changes: Any) -> int:
    """Plans and applies the change. Returns 200, or the status of the
    first refusal."""
    plan = client.post(
        f"{API_SERVER_URL}/manage/admin/cc-pair/{pair_id}/edit/plan",
        json=_proposal(pair_id, **changes),
        headers=admin.headers,
    )
    if plan.status_code != 200:
        return plan.status_code
    applied = client.post(
        f"{API_SERVER_URL}/manage/admin/cc-pair/{pair_id}/edit/apply",
        json={"plan_id": plan.json()["plan_id"]},
        headers=admin.headers,
    )
    return applied.status_code


def _check_is_on(pair_id: int) -> bool:
    with get_session_with_current_tenant() as db_session:
        pair = get_connector_credential_pair_from_id(db_session, pair_id)
        assert pair is not None
        return pair.connector.search_time_check


class _FlagOff:
    def feature_enabled_for_user_tenant(self, *_args: Any, **_kwargs: Any) -> bool:
        return False


def test_turning_the_check_on_and_off(
    sync: _Sync,
    drive: MockDrive,
    mock_llm: MockLLMScript,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S42."""
    admin = sync.admin
    assert _plan_and_apply(admin, sync.pair_id, search_time_check=False) == 200
    assert not _check_is_on(sync.pair_id)
    assert _plan_and_apply(admin, sync.pair_id, search_time_check=True) == 200
    assert _check_is_on(sync.pair_id)

    assert _plan_and_apply(admin, sync.pair_id, integration_id=None) == 400
    assert (
        _plan_and_apply(admin, sync.pair_id, access_type=AccessType.PRIVATE.value)
        == 400
    )
    assert _check_is_on(sync.pair_id)

    file_id = _named_shares(drive, _ALICE)[0]
    document_id = pair_files(sync.pair_id)[file_id]
    # The flag provider of the API, which serves in this process.
    monkeypatch.setattr(
        "ee.onyx.server.personal_index.flag.get_default_feature_flag_provider",
        _FlagOff,
    )
    # The stored check still runs with the flag off.
    clear_recheck_cache()
    drive.http.post("/_mock/calls/reset").raise_for_status()
    result = search(mock_llm, sync.alice, drive.file_name(file_id))
    assert document_id in result.document_ids
    assert _signed_in_checks(drive, _ALICE, file_id) >= 1

    member = client.get(
        f"{API_SERVER_URL}/personal-index/templates", headers=sync.alice.headers
    )
    assert member.status_code == 404, member.text
    managed = client.get(
        f"{API_SERVER_URL}/manage/admin/personal-index/templates",
        headers=admin.headers,
    )
    assert managed.status_code == 404, managed.text

    assert _plan_and_apply(admin, sync.pair_id, search_time_check=False) == 200
    assert not _check_is_on(sync.pair_id)
    assert _plan_and_apply(admin, sync.pair_id, search_time_check=True) == 400
    assert not _check_is_on(sync.pair_id)
