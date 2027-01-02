"""Version list, preview, download and restore of custom skills."""

from collections.abc import Generator
from typing import Literal
from uuid import UUID, uuid4

import pytest

from onyx.db.enums import PluginPublishingPolicy, SkillSharePermission
from onyx.server.features.skill.models import SkillPatchRequest, SkillUserShareRequest
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.skill import SkillManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestUser


@pytest.fixture
def owner() -> DATestUser:
    return UserManager.create(name=f"versions_owner_{uuid4().hex[:8]}")


@pytest.mark.parametrize("actor_role", ["owner", "editor", "admin"])
def test_list_preview_download_and_restore(
    owner: DATestUser,
    admin_user: DATestUser,
    actor_role: Literal["owner", "editor", "admin"],
) -> None:
    skill = SkillManager.create_from_editor(
        owner,
        name=f"history-{uuid4().hex[:8]}",
        description="Original description",
        instructions_markdown="Original instructions",
        upload_bytes=b"original attachment",
        upload_filename="reference.txt",
    )
    actor = owner if actor_role == "owner" else admin_user
    if actor_role == "editor":
        actor = UserManager.create(name=f"versions_editor_{uuid4().hex[:8]}")
        SkillManager.share(
            skill,
            owner,
            user_shares=[
                SkillUserShareRequest(
                    user_id=UUID(actor.id), permission=SkillSharePermission.EDITOR
                )
            ],
        )
    SkillManager.patch_custom(
        skill,
        owner,
        SkillPatchRequest(
            description="Updated description",
            instructions_markdown="Updated instructions",
        ),
    )
    SkillManager.upload_files(skill, b"new attachment", "new.txt", owner)

    history = SkillManager.list_versions(skill.id, actor)
    assert [version.version_number for version in history] == [3, 2, 1]
    assert [version.is_current for version in history] == [True, False, False]
    original = history[-1]
    assert original.created_by_email == owner.email
    assert original.created_at.tzinfo is not None

    preview = SkillManager.preview_version(skill.id, original.id, actor)
    assert preview.description == "Original description"
    assert preview.instructions_markdown == "Original instructions"

    with SkillManager.download_version(skill.id, original.id, actor) as bundle:
        assert sorted(bundle.namelist()) == ["SKILL.md", "reference.txt"]
        assert "Original instructions" in bundle.read("SKILL.md").decode()
        assert bundle.read("reference.txt") == b"original attachment"

    restored = SkillManager.restore_version(skill.id, original.id, history[0].id, actor)
    assert restored.description == "Original description"
    assert restored.instructions_markdown == "Original instructions"
    assert [(file.path, file.size) for file in restored.files] == [
        ("reference.txt", 19)
    ]
    assert restored.current_version_number == 4

    after = SkillManager.list_versions(skill.id, actor)
    assert [version.version_number for version in after] == [4, 3, 2, 1]
    assert after[0].id == restored.current_version_id
    assert after[0].created_by_email == actor.email
    assert after[0].is_current
    assert [version.id for version in after[1:]] == [version.id for version in history]
    assert SkillManager.get_for_user(skill.id, owner).description == (
        "Original description"
    )
    assert SkillManager.get_for_user(skill.id, owner).current_version_number == 4


def test_restore_with_a_stale_base_is_refused(owner: DATestUser) -> None:
    skill = SkillManager.create_custom(owner, description="First")
    SkillManager.patch_custom(skill, owner, SkillPatchRequest(description="Second"))
    current, original = SkillManager.list_versions(skill.id, owner)

    response = SkillManager.restore_version_response(
        skill.id, original.id, original.id, owner
    )

    assert response.status_code == 409
    assert response.json()["error_code"] == "PLUGIN_VERSION_STALE"
    assert [version.id for version in SkillManager.list_versions(skill.id, owner)] == [
        current.id,
        original.id,
    ]


def test_restore_of_the_current_content_adds_no_version(owner: DATestUser) -> None:
    skill = SkillManager.create_custom(owner, description="First")
    SkillManager.patch_custom(skill, owner, SkillPatchRequest(description="Second"))
    current, original = SkillManager.list_versions(skill.id, owner)

    unchanged = SkillManager.restore_version(skill.id, current.id, current.id, owner)
    assert unchanged.current_version_id == current.id
    restored = SkillManager.restore_version(skill.id, original.id, current.id, owner)
    assert restored.current_version_number == 3
    history = SkillManager.list_versions(skill.id, owner)

    again = SkillManager.restore_version(skill.id, original.id, history[0].id, owner)

    assert again.current_version_id == history[0].id
    assert SkillManager.list_versions(skill.id, owner) == history


@pytest.fixture
def open_publishing_after(admin_user: DATestUser) -> Generator[None, None, None]:
    yield
    SkillManager.set_publishing(PluginPublishingPolicy.OPEN, admin_user)


@pytest.mark.usefixtures("open_publishing_after")
def test_viewers_read_their_version_and_earlier_ones_but_cannot_change_them(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    """A Can use share runs the current version; an organization member, who
    sees the skill only because it is published, runs the published one.
    Neither reads a newer version or one that waits for review."""
    SkillManager.set_publishing(PluginPublishingPolicy.OPEN, admin_user)
    shared_viewer = UserManager.create(name=f"versions_viewer_{uuid4().hex[:8]}")
    org_member = UserManager.create(name=f"versions_member_{uuid4().hex[:8]}")
    skill = SkillManager.create_from_editor(
        owner,
        name=f"history-{uuid4().hex[:8]}",
        description="Version one",
        instructions_markdown="First instructions",
        upload_bytes=b"first attachment",
        upload_filename="reference.txt",
    )
    SkillManager.share(
        skill,
        owner,
        user_shares=[
            SkillUserShareRequest(
                user_id=UUID(shared_viewer.id), permission=SkillSharePermission.VIEWER
            )
        ],
    )
    SkillManager.publish(skill.id, owner)
    SkillManager.patch_custom(skill, owner, SkillPatchRequest(description="Two"))
    SkillManager.set_publishing(PluginPublishingPolicy.REQUIRES_REVIEW, admin_user)
    SkillManager.publish(skill.id, owner)
    SkillManager.patch_custom(
        skill,
        owner,
        SkillPatchRequest(
            description="Version three", instructions_markdown="Third instructions"
        ),
    )
    owner_history = SkillManager.list_versions(skill.id, owner)
    current, pending, published = owner_history
    assert [version.review_status for version in owner_history] == [
        "draft",
        "pending",
        "published",
    ]
    assert [version.user_runs for version in owner_history] == [True, False, False]

    for viewer, readable, hidden in (
        (shared_viewer, [current, published], [pending]),
        (org_member, [published], [current, pending]),
    ):
        runs = readable[0]
        history = SkillManager.list_versions(skill.id, viewer)
        assert [version.id for version in history] == [
            version.id for version in readable
        ]
        assert [version.user_runs for version in history] == [
            version.id == runs.id for version in history
        ]
        assert (
            SkillManager.preview_version(skill.id, published.id, viewer).description
            == "Version one"
        )
        file = SkillManager.version_get(
            skill.id, published.id, "file", viewer, params={"path": "reference.txt"}
        )
        file.raise_for_status()
        assert file.json()["text"] == "first attachment"
        with SkillManager.download_version(skill.id, runs.id, viewer) as bundle:
            assert sorted(bundle.namelist()) == ["SKILL.md", "reference.txt"]

        for version in hidden:
            for response in (
                client.get(
                    f"{API_SERVER_URL}/plugins/{skill.id}/versions/{version.id}",
                    headers=viewer.headers,
                ),
                SkillManager.version_get(
                    skill.id, version.id, "file", viewer, params={"path": "SKILL.md"}
                ),
                SkillManager.version_get(skill.id, version.id, "bundle", viewer),
            ):
                assert response.status_code == 404
                assert response.json()["detail"] == "Skill version not found."

        patch = client.patch(
            f"{API_SERVER_URL}/plugins/{skill.id}",
            json={"description": "Changed by a viewer"},
            headers=viewer.headers,
        )
        restore = SkillManager.restore_version_response(
            skill.id, published.id, current.id, viewer
        )
        publish = SkillManager.publish_response(skill.id, viewer, current.id)
        for response in (patch, restore, publish):
            assert response.status_code == 404
            assert response.json()["detail"] == "Skill not found"

    assert SkillManager.list_versions(skill.id, owner) == owner_history


@pytest.mark.usefixtures("open_publishing_after")
def test_a_denied_version_stays_hidden_after_a_newer_publish(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    """A denial hides its version from viewers also after an admin approves
    and publishes a newer version."""
    SkillManager.set_publishing(PluginPublishingPolicy.OPEN, admin_user)
    org_member = UserManager.create(name=f"versions_member_{uuid4().hex[:8]}")
    skill = SkillManager.create_custom(owner)
    SkillManager.publish(skill.id, owner)
    SkillManager.set_publishing(PluginPublishingPolicy.REQUIRES_REVIEW, admin_user)
    SkillManager.patch_custom(skill, owner, SkillPatchRequest(description="Two"))
    SkillManager.publish(skill.id, owner)
    denied = SkillManager.list_versions(skill.id, owner)[0]
    SkillManager.review(skill.id, denied.id, "deny", admin_user, reason="No")
    SkillManager.patch_custom(skill, owner, SkillPatchRequest(description="Three"))
    SkillManager.publish(skill.id, owner)
    approved = SkillManager.list_versions(skill.id, owner)[0]
    SkillManager.review(skill.id, approved.id, "approve", admin_user)

    owner_history = SkillManager.list_versions(skill.id, owner)
    assert [version.version_number for version in owner_history] == [3, 2, 1]
    assert owner_history[1].id == denied.id
    history = SkillManager.list_versions(skill.id, org_member)
    assert [version.version_number for version in history] == [3, 1]
    for response in (
        client.get(
            f"{API_SERVER_URL}/plugins/{skill.id}/versions/{denied.id}",
            headers=org_member.headers,
        ),
        SkillManager.version_get(
            skill.id, denied.id, "file", org_member, params={"path": "SKILL.md"}
        ),
        SkillManager.version_get(skill.id, denied.id, "bundle", org_member),
    ):
        assert response.status_code == 404
        assert response.json()["detail"] == "Skill version not found."


@pytest.mark.usefixtures("open_publishing_after")
def test_a_denied_version_that_an_admin_publishes_stays_readable(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    """A direct publish overrides the denial of its version. The author's
    activity lists only the real request and its denial, and does not name
    the admin."""
    SkillManager.set_publishing(PluginPublishingPolicy.OPEN, admin_user)
    org_member = UserManager.create(name=f"versions_member_{uuid4().hex[:8]}")
    skill = SkillManager.create_custom(owner)
    SkillManager.publish(skill.id, owner)
    SkillManager.set_publishing(PluginPublishingPolicy.REQUIRES_REVIEW, admin_user)
    SkillManager.patch_custom(skill, owner, SkillPatchRequest(description="Two"))
    SkillManager.publish(skill.id, owner)
    denied = SkillManager.list_versions(skill.id, owner)[0]
    SkillManager.review(skill.id, denied.id, "deny", admin_user, reason="No")
    SkillManager.publish(skill.id, admin_user)
    SkillManager.patch_custom(skill, owner, SkillPatchRequest(description="Three"))
    SkillManager.publish(skill.id, admin_user)

    history = SkillManager.list_versions(skill.id, org_member)
    assert [version.version_number for version in history] == [3, 2, 1]
    assert history[0].user_runs
    assert (
        SkillManager.preview_version(skill.id, denied.id, org_member).description
        == "Two"
    )
    with SkillManager.download_version(skill.id, denied.id, org_member) as bundle:
        assert "SKILL.md" in bundle.namelist()
    activity = client.get(
        f"{API_SERVER_URL}/plugins/{skill.id}/activity", headers=owner.headers
    )
    activity.raise_for_status()
    assert admin_user.email not in activity.text
    assert sorted(
        (event["kind"], event["version_number"])
        for event in activity.json()
        if event["kind"] != "version_saved"
    ) == [("denied", 2), ("review_requested", 2)]


def test_users_who_cannot_view_the_skill_get_its_not_found(
    owner: DATestUser,
) -> None:
    stranger = UserManager.create(name=f"versions_stranger_{uuid4().hex[:8]}")
    skill = SkillManager.create_custom(owner)
    version = SkillManager.list_versions(skill.id, owner)[0]
    detail = client.get(
        f"{API_SERVER_URL}/plugins/{skill.id}", headers=stranger.headers
    )
    assert detail.status_code == 404

    url = f"{API_SERVER_URL}/plugins/{skill.id}"
    for response in (
        client.get(f"{url}/versions", headers=stranger.headers),
        client.get(f"{url}/versions/{version.id}", headers=stranger.headers),
        SkillManager.version_get(
            skill.id, version.id, "file", stranger, params={"path": "SKILL.md"}
        ),
        client.get(f"{url}/versions/{version.id}/bundle", headers=stranger.headers),
        SkillManager.restore_version_response(
            skill.id, version.id, version.id, stranger
        ),
    ):
        assert response.status_code == 404
        assert response.json()["detail"] == detail.json()["detail"]
    assert len(SkillManager.list_versions(skill.id, owner)) == 1


def test_version_of_another_skill_is_not_found(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    own_skill = SkillManager.create_custom(owner)
    other_skill = SkillManager.create_custom(admin_user)
    other_version = SkillManager.list_versions(other_skill.id, admin_user)[0]
    own_version = SkillManager.list_versions(own_skill.id, owner)[0]

    preview = client.get(
        f"{API_SERVER_URL}/plugins/{own_skill.id}/versions/{other_version.id}",
        headers=owner.headers,
    )
    restore = SkillManager.restore_version_response(
        own_skill.id, other_version.id, own_version.id, owner
    )

    for response in (preview, restore):
        assert response.status_code == 404
        assert response.json()["detail"] == "Skill version not found."
