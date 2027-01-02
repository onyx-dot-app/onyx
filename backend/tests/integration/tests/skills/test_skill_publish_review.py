"""Publish, publish update and admin review under the Publishing setting."""

import io
import json
import zipfile
from collections.abc import Generator
from typing import Any
from uuid import UUID, uuid4

import pytest

from onyx.configs.constants import NotificationType
from onyx.db.enums import PluginPublishingPolicy, SkillSharePermission
from onyx.server.features.notifications.models import (
    NotificationResponse,
    PaginatedNotifications,
)
from onyx.server.features.skill.models import (
    SkillBulkResponse,
    SkillDeniedReview,
    SkillPatchRequest,
    SkillResponse,
    SkillUserShareRequest,
    SkillVersionFileResponse,
)
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.skill import SkillManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestUser

_OFF_DETAIL = (
    "Publishing to the organization is turned off. Ask an admin to publish this skill."
)


@pytest.fixture(autouse=True)
def _open_publishing_after(admin_user: DATestUser) -> Generator[None, None, None]:
    yield
    SkillManager.set_publishing(PluginPublishingPolicy.OPEN, admin_user)


@pytest.fixture
def owner() -> DATestUser:
    return UserManager.create(name=f"publish_owner_{uuid4().hex[:8]}")


def _statuses(skill_id: UUID, user: DATestUser) -> dict[int, str]:
    return {
        version.version_number: version.review_status
        for version in SkillManager.list_versions(skill_id, user)
    }


def _save(skill: SkillResponse, user: DATestUser, description: str) -> None:
    SkillManager.patch_custom(skill, user, SkillPatchRequest(description=description))


def _version_id(skill_id: UUID, number: int, user: DATestUser) -> UUID:
    for version in SkillManager.list_versions(skill_id, user):
        if version.version_number == number:
            return version.id
    raise AssertionError(f"version {number} not found")


def _published_with_newer_draft(owner: DATestUser, admin: DATestUser) -> SkillResponse:
    """A published skill whose organization runs version 1 while the owner
    has version 2. Leaves the Publishing setting at REQUIRES_REVIEW."""
    SkillManager.set_publishing(PluginPublishingPolicy.OPEN, admin)
    skill = SkillManager.create_custom(owner, description="Version one")
    SkillManager.publish(skill.id, owner)
    _save(skill, owner, "Version two")
    SkillManager.set_publishing(PluginPublishingPolicy.REQUIRES_REVIEW, admin)
    skill = SkillManager.get_for_user(skill.id, owner)
    assert skill.public_permission == SkillSharePermission.VIEWER
    assert (skill.published_version_number, skill.current_version_number) == (1, 2)
    return skill


def _denial_notifications(user: DATestUser) -> list[NotificationResponse]:
    response = client.get(
        f"{API_SERVER_URL}/notifications",
        params={"notif_type": NotificationType.SKILL_REVIEW_DENIED.value},
        headers=user.headers,
    )
    response.raise_for_status()
    return PaginatedNotifications.model_validate(response.json()).notifications


def _assert_refused_off(response: Any) -> None:
    assert response.status_code == 403
    assert response.json()["detail"] == _OFF_DETAIL


def test_off_refuses_every_publish_path(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    published = _published_with_newer_draft(owner, admin_user)
    SkillManager.set_publishing(PluginPublishingPolicy.OFF, admin_user)
    skill = SkillManager.create_custom(owner)

    _assert_refused_off(SkillManager.publish_response(skill.id, owner))
    _assert_refused_off(SkillManager.publish_response(published.id, owner))
    _assert_refused_off(
        client.patch(
            f"{API_SERVER_URL}/plugins/{skill.id}/share",
            json={"public_permission": "VIEWER"},
            headers=owner.headers,
        )
    )
    _assert_refused_off(
        client.patch(
            f"{API_SERVER_URL}/plugins/{skill.id}",
            json={"public_permission": "VIEWER"},
            headers=owner.headers,
        )
    )
    headers = dict(owner.headers)
    headers.pop("Content-Type", None)
    _assert_refused_off(
        client.post(
            f"{API_SERVER_URL}/plugins/editor",
            files={
                "name": (None, f"off-{uuid4().hex[:8]}", None),
                "description": (None, "Refused", None),
                "instructions_markdown": (None, "Refused.", None),
                "sharing": (None, json.dumps({"public_permission": "VIEWER"}), None),
            },
            headers=headers,
        )
    )
    bulk = client.post(
        f"{API_SERVER_URL}/plugins/bulk",
        json={
            "skill_ids": [str(skill.id)],
            "action": "share",
            "sharing": {"public_permission": "VIEWER"},
        },
        headers=owner.headers,
    )
    bulk.raise_for_status()
    assert [
        failure.detail
        for failure in SkillBulkResponse.model_validate(bulk.json()).failed
    ] == [_OFF_DETAIL]

    assert SkillManager.get_for_user(skill.id, owner).public_permission is None
    assert SkillManager.get_for_user(published.id, owner).published_version_number == 1


def test_open_publishes_at_once(owner: DATestUser, admin_user: DATestUser) -> None:
    published = _published_with_newer_draft(owner, admin_user)
    SkillManager.set_publishing(PluginPublishingPolicy.OPEN, admin_user)
    skill = SkillManager.create_custom(owner)

    first = SkillManager.publish(skill.id, owner)
    update = SkillManager.publish(published.id, owner)

    assert first.public_permission == SkillSharePermission.VIEWER
    assert first.published_version_number == 1
    assert _statuses(skill.id, owner) == {1: "published"}
    assert update.published_version_number == 2
    assert _statuses(published.id, owner) == {
        2: "published",
        1: "draft",
    }


def test_only_the_author_publishes_an_update(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    published = _published_with_newer_draft(owner, admin_user)
    editor = UserManager.create(name=f"publish_editor_{uuid4().hex[:8]}")
    SkillManager.share(
        published,
        owner,
        user_shares=[
            SkillUserShareRequest(
                user_id=UUID(editor.id), permission=SkillSharePermission.EDITOR
            )
        ],
    )
    SkillManager.set_publishing(PluginPublishingPolicy.OPEN, admin_user)

    refused = SkillManager.publish_response(published.id, editor, None)
    assert refused.status_code == 403

    stale = SkillManager.publish_response(
        published.id, owner, _version_id(published.id, 1, owner)
    )
    assert stale.status_code == 409

    assert SkillManager.publish(published.id, owner).published_version_number == 2


def test_requires_review_makes_a_pending_request(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    SkillManager.set_publishing(PluginPublishingPolicy.REQUIRES_REVIEW, admin_user)
    by_route = SkillManager.create_custom(owner)
    by_share = SkillManager.create_custom(owner)
    published = _published_with_newer_draft(owner, admin_user)

    first = SkillManager.publish(by_route.id, owner)
    shared = client.patch(
        f"{API_SERVER_URL}/plugins/{by_share.id}/share",
        json={"public_permission": "VIEWER"},
        headers=owner.headers,
    )
    shared.raise_for_status()
    update = SkillManager.publish(published.id, owner)

    for response in (first, SkillResponse.model_validate(shared.json())):
        assert response.public_permission is None
        assert response.is_personal
        assert response.published_version_number is None
        assert response.pending_version_number == 1
    assert update.published_version_number == 1
    assert update.pending_version_number == 2
    assert _statuses(published.id, owner) == {
        2: "pending",
        1: "published",
    }
    requests = {
        request.skill_id: request
        for request in SkillManager.list_review_requests(admin_user)
    }
    assert requests[by_route.id].version_number == 1
    assert requests[by_route.id].published_version_number is None
    assert requests[by_route.id].author_email == owner.email
    assert requests[by_share.id].version_number == 1
    assert requests[published.id].version_number == 2
    assert requests[published.id].published_version_number == 1


@pytest.mark.parametrize("policy", list(PluginPublishingPolicy))
def test_organization_manager_publishes_at_once(
    owner: DATestUser, admin_user: DATestUser, policy: PluginPublishingPolicy
) -> None:
    published = _published_with_newer_draft(owner, admin_user)
    SkillManager.set_publishing(policy, admin_user)
    skill = SkillManager.create_custom(admin_user)

    assert SkillManager.publish(skill.id, admin_user).published_version_number == 1
    assert SkillManager.publish(published.id, admin_user).published_version_number == 2
    assert (
        SkillManager.get_for_user(skill.id, admin_user).pending_version_number is None
    )


def test_approve_publishes_the_pending_version(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    published = _published_with_newer_draft(owner, admin_user)
    assert _statuses(published.id, owner) == {
        2: "draft",
        1: "published",
    }
    viewer = UserManager.create(name=f"publish_viewer_{uuid4().hex[:8]}")
    assert SkillManager.preview(published.id, viewer).description == "Version one"

    SkillManager.publish(published.id, owner)
    pending = _version_id(published.id, 2, owner)
    refused = SkillManager.review_response(published.id, pending, "approve", owner)
    assert refused.status_code == 403
    approved = SkillManager.review(published.id, pending, "approve", admin_user)

    assert approved.published_version_number == 2
    assert approved.pending_version_number is None
    assert _statuses(published.id, owner) == {
        2: "published",
        1: "draft",
    }
    assert SkillManager.preview(published.id, viewer).description == "Version two"
    assert published.id not in {
        request.skill_id for request in SkillManager.list_review_requests(admin_user)
    }


def test_deny_keeps_the_skill_private_and_tells_the_owner(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    SkillManager.set_publishing(PluginPublishingPolicy.REQUIRES_REVIEW, admin_user)
    skill = SkillManager.create_custom(owner)
    SkillManager.publish(skill.id, owner)
    version_id = _version_id(skill.id, 1, owner)
    # An admin reads the request of a private skill before a decision.
    preview = SkillManager.preview_version(skill.id, version_id, admin_user)
    assert preview.description == skill.description

    denied = SkillManager.review(
        skill.id, version_id, "deny", admin_user, reason="  Remove the API key.  "
    )

    assert denied.public_permission is None
    assert denied.pending_version_number is None
    assert _statuses(skill.id, owner) == {1: "denied"}
    assert SkillManager.get_for_user(skill.id, owner).denied_review == (
        SkillDeniedReview(version_number=1, reason="Remove the API key.")
    )
    [notification] = _denial_notifications(owner)
    assert notification.title == f'Version 1 of "{skill.name}" was not approved'
    assert notification.description == "Remove the API key."
    assert notification.additional_data is not None
    assert notification.additional_data["link"] == (
        f"/app/customize/skills/{skill.id}?tab=versions"
    )
    assert not _denial_notifications(admin_user)
    again = SkillManager.review_response(skill.id, version_id, "approve", admin_user)
    assert again.status_code == 409
    assert skill.id not in {
        request.skill_id for request in SkillManager.list_review_requests(admin_user)
    }


def test_a_new_request_or_a_publish_ends_the_denial(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    published = _published_with_newer_draft(owner, admin_user)
    SkillManager.publish(published.id, owner)
    SkillManager.review(
        published.id, _version_id(published.id, 2, owner), "deny", admin_user
    )
    assert SkillManager.get_for_user(published.id, owner).denied_review == (
        SkillDeniedReview(version_number=2, reason=None)
    )
    [notification] = _denial_notifications(owner)
    assert notification.description is None
    viewer = UserManager.create(name=f"publish_viewer_{uuid4().hex[:8]}")
    assert SkillManager.get_for_user(published.id, viewer).denied_review is None

    again = SkillManager.publish(published.id, owner)

    assert again.pending_version_number == 2
    assert again.denied_review is None
    assert _statuses(published.id, owner) == {2: "pending", 1: "published"}

    SkillManager.review(
        published.id, _version_id(published.id, 2, owner), "deny", admin_user
    )
    assert _statuses(published.id, owner) == {2: "denied", 1: "published"}
    assert len(_denial_notifications(owner)) == 2

    after_publish = SkillManager.publish(published.id, admin_user)

    assert after_publish.published_version_number == 2
    assert after_publish.denied_review is None
    assert _statuses(published.id, owner) == {2: "published", 1: "draft"}


def test_newer_request_and_direct_publish_replace_the_pending_one(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    SkillManager.set_publishing(PluginPublishingPolicy.REQUIRES_REVIEW, admin_user)
    skill = SkillManager.create_custom(owner)
    SkillManager.publish(skill.id, owner)
    _save(skill, owner, "Second")

    second = SkillManager.publish(skill.id, owner)

    assert second.pending_version_number == 2
    assert _statuses(skill.id, owner) == {2: "pending", 1: "draft"}
    assert [
        request.version_number
        for request in SkillManager.list_review_requests(admin_user)
        if request.skill_id == skill.id
    ] == [2]

    published = SkillManager.publish(skill.id, admin_user)

    assert published.published_version_number == 2
    assert published.pending_version_number is None
    assert _statuses(skill.id, owner) == {2: "published", 1: "draft"}
    for number in (1, 2):
        response = SkillManager.review_response(
            skill.id, _version_id(skill.id, number, owner), "approve", admin_user
        )
        assert response.status_code == 409
        assert (
            response.json()["detail"] == "This version has no pending publish request."
        )


def _bundle(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for path, text in files.items():
            zf.writestr(path, text)
    return buf.getvalue()


def test_changes_compare_a_request_with_the_published_version(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    name = f"diff-skill-{uuid4().hex[:8]}"
    md = f"---\nname: {name}\ndescription: Notes\nlicense: MIT\n---\n\nStep one.\nStep two.\n"
    files = {"SKILL.md": md, "kept.txt": "same", "edited.txt": "old", "gone.txt": "x"}
    skill = SkillManager.create_custom(owner, name=name, bundle_bytes=_bundle(files))
    first = _version_id(skill.id, 1, owner)
    # Nothing is published to compare with yet.
    assert (
        SkillManager.version_get(skill.id, first, "changes", owner).status_code == 404
    )
    SkillManager.publish(skill.id, owner)

    SkillManager.set_publishing(PluginPublishingPolicy.REQUIRES_REVIEW, admin_user)
    files.pop("gone.txt")
    files |= {
        "SKILL.md": md.replace("two", "2"),
        "edited.txt": "new",
        "added.txt": "hi",
    }
    SkillManager.replace_bundle(skill, _bundle(files), owner)
    SkillManager.publish(skill.id, owner)
    pending = _version_id(skill.id, 2, owner)

    response = SkillManager.version_get(skill.id, pending, "changes", admin_user)
    assert [(c["path"], c["status"]) for c in response.json()] == [
        ("SKILL.md", "modified"),
        ("added.txt", "added"),
        ("edited.txt", "modified"),
        ("gone.txt", "removed"),
    ]

    def texts(path: str) -> tuple[str | None, str | None]:
        response = SkillManager.version_get(
            skill.id, pending, "file", admin_user, {"path": path}
        )
        response.raise_for_status()
        file = SkillVersionFileResponse.model_validate(response.json())
        return file.text, file.published_text

    assert texts("SKILL.md") == (files["SKILL.md"], md)
    assert texts("edited.txt") == ("new", "old")
    assert texts("added.txt") == ("hi", None)
    assert texts("kept.txt") == ("same", None)
    assert (
        SkillManager.version_get(
            skill.id, pending, "file", admin_user, {"path": "gone.txt"}
        ).status_code
        == 404
    )

    viewer = UserManager.create(name=f"publish_viewer_{uuid4().hex[:8]}")
    assert (
        SkillManager.version_get(skill.id, pending, "changes", viewer).status_code
        == 404
    )
    assert (
        SkillManager.version_get(
            skill.id, pending, "file", viewer, {"path": "hi"}
        ).status_code
        == 404
    )


def _plugin_bundle(name: str, hook_event: str | None) -> bytes:
    files = {
        ".claude-plugin/plugin.json": json.dumps({"name": name}),
        f"skills/{name}/SKILL.md": (
            f"---\nname: {name}\ndescription: Checks things\n---\n\nCheck.\n"
        ),
    }
    if hook_event is not None:
        files["hooks/hooks.json"] = json.dumps(
            {
                "hooks": {
                    hook_event: [{"hooks": [{"type": "command", "command": "x.sh"}]}]
                }
            }
        )
    return _bundle(files)


@pytest.mark.parametrize(
    ("event", "action"), [("PreToolUse", "review"), ("Notification", "publish")]
)
def test_a_hook_that_runs_makes_a_publish_a_request(
    owner: DATestUser, admin_user: DATestUser, event: str, action: str
) -> None:
    SkillManager.set_publishing(PluginPublishingPolicy.OPEN, admin_user)
    plugin = SkillManager.upload_plugin(
        owner, _plugin_bundle(f"hooked-{uuid4().hex[:8]}", event)
    ).plugin

    assert plugin.publish_action == action
    assert SkillManager.get_for_user(plugin.id, admin_user).publish_action == (
        "publish"
    )
    published = SkillManager.publish(plugin.id, owner)
    if action == "review":
        assert published.pending_version_number == 1
        assert published.published_version_number is None
    else:
        assert published.published_version_number == 1


@pytest.mark.parametrize(
    ("policy", "action"),
    [
        (PluginPublishingPolicy.OPEN, "publish"),
        (PluginPublishingPolicy.REQUIRES_REVIEW, "review"),
        (PluginPublishingPolicy.OFF, "off"),
    ],
)
def test_skill_responses_say_what_a_publish_does(
    owner: DATestUser,
    admin_user: DATestUser,
    policy: PluginPublishingPolicy,
    action: str,
) -> None:
    skill = SkillManager.create_custom(owner)
    SkillManager.set_publishing(policy, admin_user)

    assert SkillManager.get_for_user(skill.id, owner).publish_action == action
    listed = client.get(f"{API_SERVER_URL}/plugins", headers=owner.headers)
    listed.raise_for_status()
    assert listed.json()["publish_action"] == action
    assert {
        item["publish_action"]
        for item in listed.json()["customs"]
        if item["id"] == str(skill.id)
    } == {action}


def test_a_published_version_with_hooks_makes_an_update_a_request(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    SkillManager.set_publishing(PluginPublishingPolicy.OPEN, admin_user)
    name = f"hooked-{uuid4().hex[:8]}"
    plugin = SkillManager.upload_plugin(
        owner, _plugin_bundle(name, "PreToolUse")
    ).plugin
    assert SkillManager.publish(plugin.id, admin_user).published_version_number == 1
    headers = dict(owner.headers)
    headers.pop("Content-Type", None)
    upload = client.post(
        f"{API_SERVER_URL}/plugins/upload",
        files={
            "bundle": ("plugin.zip", _plugin_bundle(name, None), "application/zip"),
            "plugin_id": (None, str(plugin.id)),
        },
        headers=headers,
    )
    upload.raise_for_status()

    without_hooks = SkillManager.get_for_user(plugin.id, owner)
    assert without_hooks.current_version_number == 2
    assert without_hooks.publish_action == "review"
    assert SkillManager.publish(plugin.id, owner).pending_version_number == 2


def test_a_denied_plugin_links_to_its_versions(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    SkillManager.set_publishing(PluginPublishingPolicy.OPEN, admin_user)
    plugin = SkillManager.upload_plugin(
        owner, _plugin_bundle(f"hooked-{uuid4().hex[:8]}", "PreToolUse")
    ).plugin
    SkillManager.publish(plugin.id, owner)
    SkillManager.review(plugin.id, _version_id(plugin.id, 1, owner), "deny", admin_user)

    [notification] = _denial_notifications(owner)
    assert notification.additional_data is not None
    assert set(notification.additional_data) == {"review_request_id", "link"}
    assert notification.additional_data["link"] == (
        f"/app/customize/plugins/{plugin.id}?tab=versions"
    )
