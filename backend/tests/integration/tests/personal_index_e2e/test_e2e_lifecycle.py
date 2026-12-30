"""Module C: the lifecycle of user pairs and templates. Users hide, stop
and connect again, and disconnect; the admin deactivates and deletes users,
edits the template, changes who may connect, and deletes the template."""

import os

import pytest

from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.mock_llm import MockLLMScript
from tests.integration.common_utils.managers.user_group import UserGroupManager
from tests.integration.common_utils.personal_index_e2e import (
    ALICE_DRIVE,
    BOB_DRIVE,
    CAROL_DRIVE,
    MockDrive,
    World,
    connection_row,
    document_exists,
    member_template,
    member_templates,
    pair_exists,
    pair_files,
    poll,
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

_TEMPLATES = f"{API_SERVER_URL}/manage/admin/personal-index/templates"


def _alice_only(drive: MockDrive) -> str:
    own = (
        drive.visible_files(ALICE_DRIVE)
        - drive.visible_files(BOB_DRIVE)
        - drive.visible_files(CAROL_DRIVE)
    )
    assert own
    return min(own)


def _shared(drive: MockDrive) -> str:
    common = drive.visible_files(ALICE_DRIVE) & drive.visible_files(BOB_DRIVE)
    assert common
    return min(common)


def _template_detail(admin: DATestUser, template_id: int) -> dict:
    response = client.get(f"{_TEMPLATES}/{template_id}", headers=admin.headers)
    assert response.status_code == 200, response.text
    return response.json()


def _gone(pair_id: int) -> None:
    poll(
        lambda: pair_exists(pair_id),
        lambda exists: not exists,
        f"Pair {pair_id} was not deleted",
    )


def test_hide_from_chat(
    world: World, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S21."""
    alice = world.alice
    own = _alice_only(drive)
    document_id = pair_files(alice.pair_id)[own]
    query = drive.file_name(own)

    def hide(hidden: bool) -> None:
        response = client.post(
            f"{API_SERVER_URL}/personal-index/templates/{world.template_id}/hidden",
            json={"hidden": hidden},
            headers=alice.user.headers,
        )
        assert response.status_code == 200, response.text
        assert response.json()["hidden_from_chat"] is hidden

    hide(True)
    drive.http.post("/_mock/calls/reset").raise_for_status()
    hidden = search(mock_llm, alice.user, query)
    assert document_id not in hidden.document_ids
    assert hidden.notices == []
    assert drive.calls(email=ALICE_DRIVE, op="drive.files.get") == []

    hide(False)
    assert document_id in search(mock_llm, alice.user, query).document_ids


def test_stop_indexing_and_connect_again(
    world: World, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S22."""
    alice, bob = world.alice, world.bob
    own, shared = _alice_only(drive), _shared(drive)
    files = pair_files(alice.pair_id)

    response = client.delete(
        f"{API_SERVER_URL}/personal-index/templates/{world.template_id}/connection",
        headers=alice.user.headers,
    )
    assert response.status_code == 204, response.text
    # Connect again at once, while the old pair may still be deleting.
    again = start_connect(alice.user, world.template_id)
    assert again.state == "connected", again
    assert again.cc_pair_id is not None and again.cc_pair_id != alice.pair_id
    _gone(alice.pair_id)
    row = connection_row(world.integration_id, alice.user)
    assert row is not None and row.status == "connected"
    assert pair_files(bob.pair_id)[shared] == files[shared]

    wait_for_index(again.cc_pair_id, world.admin)
    wait_for_metadata_sync(again.cc_pair_id)
    assert set(pair_files(again.cc_pair_id)) == drive.visible_files(ALICE_DRIVE)
    assert files[own] in search(mock_llm, alice.user, drive.file_name(own)).document_ids


def test_disconnect_account_deletes_only_that_users_pair(
    world: World, drive: MockDrive, mock_llm: MockLLMScript
) -> None:
    """S23."""
    alice, bob = world.alice, world.bob
    own, shared = _alice_only(drive), _shared(drive)
    files = pair_files(alice.pair_id)

    response = client.delete(
        f"{API_SERVER_URL}/integrations/{world.integration_id}/connection",
        headers=alice.user.headers,
    )
    assert response.status_code in (200, 204), response.text
    _gone(alice.pair_id)
    assert connection_row(world.integration_id, alice.user) is None
    assert member_template(alice.user, world.template_id)["state"] == "not_connected"
    poll(
        lambda: document_exists(files[own]),
        lambda exists: not exists,
        "The document only Alice's pair held was not deleted",
    )
    assert pair_files(bob.pair_id)[shared] == files[shared]
    shared_name = drive.file_name(shared)
    assert files[shared] not in search(mock_llm, alice.user, shared_name).document_ids
    assert files[shared] in search(mock_llm, bob.user, shared_name).document_ids


def test_deactivated_and_deleted_users_lose_their_pairs(world: World) -> None:
    """S24."""
    admin, bob, carol = world.admin, world.bob, world.carol

    def admin_call(method: str, path: str, email: str) -> None:
        response = client.request(
            method,
            f"{API_SERVER_URL}/manage/admin/{path}",
            json={"user_email": email},
            headers=admin.headers,
        )
        assert response.status_code == 200, response.text

    admin_call("PATCH", "deactivate-user", carol.user.email)
    _gone(carol.pair_id)
    assert connection_row(world.integration_id, carol.user) is None
    admin_call("PATCH", "activate-user", carol.user.email)
    assert member_template(carol.user, world.template_id)["state"] == "not_connected"

    # A user must be inactive before deletion.
    admin_call("PATCH", "deactivate-user", bob.user.email)
    admin_call("DELETE", "delete-user", bob.user.email)
    _gone(bob.pair_id)
    detail = _template_detail(admin, world.template_id)
    assert {child["cc_pair_id"] for child in detail["children"]} == {
        world.alice.pair_id
    }


def test_template_edit_reaches_every_pair(world: World, drive: MockDrive) -> None:
    """S25: turning off "shared with me" removes those files from each
    pair; a stale plan is refused."""
    admin = world.admin
    detail = _template_detail(admin, world.template_id)
    proposal = {
        "name": detail["name"],
        "connector_specific_config": {
            **detail["connector_specific_config"],
            "include_files_shared_with_me": False,
        },
        "refresh_freq": detail["refresh_freq"],
        "prune_freq": detail["prune_freq"],
    }
    plan = client.post(
        f"{_TEMPLATES}/{world.template_id}/edit/plan",
        json=proposal,
        headers=admin.headers,
    )
    assert plan.status_code == 200, plan.text
    plan_id = plan.json()["plan_id"]
    applied = client.post(
        f"{_TEMPLATES}/{world.template_id}/edit/apply",
        json={"plan_id": plan_id},
        headers=admin.headers,
    )
    assert applied.status_code == 200, applied.text
    assert set(applied.json()["cc_pair_ids"]) == {
        reader.pair_id for reader in world.readers()
    }
    stale = client.post(
        f"{_TEMPLATES}/{world.template_id}/edit/apply",
        json={"plan_id": plan_id},
        headers=admin.headers,
    )
    assert 400 <= stale.status_code < 500, stale.text

    for reader in world.readers():
        owned = {
            file_id
            for file_id in drive.visible_files(reader.email)
            if (file := drive.file(file_id)) is not None
            and file.get("owner") == reader.email
        }
        poll(
            lambda reader=reader: set(pair_files(reader.pair_id)),
            lambda held, owned=owned: held <= owned,
            f"Shared-with-me files stayed in pair {reader.pair_id}",
            timeout_s=300,
        )


def test_connect_settings_change(world: World, admin_user: DATestUser) -> None:
    """S26: the directory and Connect follow the setting. Existing pairs
    stay and keep indexing (current behavior; depends on Q4)."""
    group = UserGroupManager.create(admin_user, user_ids=[world.bob.user.id])

    def settings(body: dict) -> None:
        response = client.patch(
            f"{_TEMPLATES}/{world.template_id}/connect-settings",
            json=body,
            headers=admin_user.headers,
        )
        assert response.status_code == 200, response.text

    settings({"connect_public": False, "connect_group_ids": [group.id]})
    templates_of_alice = member_templates(world.alice.user)
    assert world.template_id in templates_of_alice
    assert pair_exists(world.alice.pair_id)

    settings({"connect_enabled": False})
    assert pair_exists(world.alice.pair_id)
    assert pair_exists(world.bob.pair_id)


def test_status_page_counts(world: World) -> None:
    """S27."""
    admin = world.admin
    listing = client.get(_TEMPLATES, headers=admin.headers)
    assert listing.status_code == 200, listing.text
    summary = next(t for t in listing.json() if t["connector_id"] == world.template_id)
    assert summary["connected_count"] == 3
    assert summary["error_count"] == 0
    detail = _template_detail(admin, world.template_id)
    assert {child["cc_pair_id"] for child in detail["children"]} == {
        reader.pair_id for reader in world.readers()
    }
    assert {child["user_email"] for child in detail["children"]} == {
        reader.user.email for reader in world.readers()
    }


def test_template_delete_removes_every_pair(world: World, drive: MockDrive) -> None:
    """S28."""
    admin = world.admin
    files = pair_files(world.alice.pair_id)
    response = client.delete(f"{_TEMPLATES}/{world.template_id}", headers=admin.headers)
    assert response.status_code == 204, response.text
    for reader in world.readers():
        _gone(reader.pair_id)
    poll(
        lambda: (
            client.get(
                f"{_TEMPLATES}/{world.template_id}", headers=admin.headers
            ).status_code
        ),
        lambda status: status == 404,
        "The template row stayed after its last pair",
    )
    assert world.template_id not in member_templates(world.alice.user)
    assert not any(document_exists(document_id) for document_id in files.values())
    assert drive.visible_files(ALICE_DRIVE)
