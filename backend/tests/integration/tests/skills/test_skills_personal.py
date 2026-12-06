"""Personal (user-level) skill API tests (HTTP boundary).

Covers the user-facing ``POST /plugins/skill-bundle``,
``PUT /plugins/{id}/bundle``, and ``DELETE /plugins/{id}``
endpoints: ownership/visibility rules, reserved names, duplicate names,
promotion to org-wide, and admin disable as a reversible mute.
"""

from __future__ import annotations

import io
import zipfile
from uuid import UUID, uuid4

import httpx2
import pytest

from onyx.db.enums import SkillSharePermission
from onyx.server.features.skill.models import SkillPatchRequest, SkillUserShareRequest
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.skill import (
    SkillManager,
    build_minimal_bundle,
)
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestUser


@pytest.fixture
def other_basic_user(admin_user: DATestUser) -> DATestUser:  # noqa: ARG001
    # admin_user dependency ensures this user gets the BASIC role
    return UserManager.create(name=f"other_basic_{uuid4().hex[:8]}")


def _user_custom_names(user: DATestUser) -> list[str]:
    return [skill.name for skill in SkillManager.list_for_user(user).customs]


def test_create_personal_skill_visibility(
    admin_user: DATestUser,
    basic_user: DATestUser,
    other_basic_user: DATestUser,
) -> None:
    name = f"personal-vis-{uuid4().hex[:6]}"
    skill = SkillManager.create_personal(basic_user, name=name)
    assert skill.is_personal is True
    assert skill.public_permission is None

    own_list = SkillManager.list_for_user(basic_user).customs
    mine = [skill for skill in own_list if skill.name == name]
    assert len(mine) == 1
    assert mine[0].is_personal is True

    assert name not in _user_custom_names(other_basic_user)

    response = client.get(
        f"{API_SERVER_URL}/plugins/{skill.id}",
        headers=other_basic_user.headers,
    )
    assert response.status_code == 404

    admin_customs = SkillManager.list_all(admin_user).customs
    admin_match = [skill for skill in admin_customs if skill.name == name]
    assert len(admin_match) == 1
    assert admin_match[0].is_personal is True


def test_create_personal_skill_from_editor(basic_user: DATestUser) -> None:
    suffix = uuid4().hex[:6]
    name = f"editor-skill-{suffix}"

    skill = SkillManager.create_from_editor(
        basic_user,
        name=name,
        description="Created without an uploaded bundle",
        instructions_markdown="# Workflow\n\nFollow these steps.",
        upload_bytes=b"supporting context",
        upload_filename="context.txt",
    )

    editable = SkillManager.get_editable(skill.id, basic_user)
    assert skill.name == f"editor-skill-{suffix}"
    assert skill.is_personal is True
    assert editable.instructions_markdown == "# Workflow\n\nFollow these steps."
    assert [file.path for file in editable.files] == ["context.txt"]


def test_upload_supporting_files_merges_and_bundle_upload_replaces(
    basic_user: DATestUser,
) -> None:
    original_name = f"original-{uuid4().hex[:6]}"
    skill = SkillManager.create_from_editor(
        basic_user,
        name=original_name,
        description="Original description",
        instructions_markdown="Original instructions.",
    )

    supporting = io.BytesIO()
    with zipfile.ZipFile(supporting, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("scripts/run.py", "print('hello')\n")
        zf.writestr("references/context.md", "Context")
    merged = SkillManager.upload_files(
        skill,
        supporting.getvalue(),
        "supporting.zip",
        basic_user,
    )
    assert [file.path for file in merged.files] == [
        "references/context.md",
        "scripts/run.py",
    ]
    assert merged.name == original_name

    after_removal = SkillManager.remove_file(skill, "scripts/run.py", basic_user)
    assert [file.path for file in after_removal.files] == ["references/context.md"]
    assert after_removal.instructions_markdown == "Original instructions."

    replacement = io.BytesIO()
    with zipfile.ZipFile(replacement, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            f"{original_name}/SKILL.md",
            f"---\nname: {original_name}\ndescription: Replaced bundle\n---\n\n"
            "Replacement instructions.",
        )
        zf.writestr(f"{original_name}/new.txt", "new")
    replaced = SkillManager.upload_files(
        skill,
        replacement.getvalue(),
        "replacement.zip",
        basic_user,
    )
    assert replaced.name == original_name
    assert replaced.description == "Replaced bundle"
    assert replaced.instructions_markdown == "Replacement instructions."
    assert [file.path for file in replaced.files] == ["new.txt"]


def test_create_personal_skill_accepts_wrapped_directory(
    basic_user: DATestUser,
) -> None:
    name = f"personal-wrapped-{uuid4().hex[:6]}"
    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            f"{name}/SKILL.md",
            f"---\nname: {name}\ndescription: Wrapped directory\n---\n\n"
            "Use the supporting script.",
        )

    skill = SkillManager.create_personal(
        basic_user,
        name=name,
        bundle_bytes=bundle.getvalue(),
    )

    assert skill.name == name
    assert skill.description == "Wrapped directory"


def test_owner_can_fetch_own_personal_skill(basic_user: DATestUser) -> None:
    name = f"personal-fetch-{uuid4().hex[:6]}"
    skill = SkillManager.create_personal(basic_user, name=name)

    fetched = SkillManager.get_for_user(str(skill.id), basic_user)
    assert fetched.name == name
    assert fetched.is_personal is True


def test_owner_can_replace_bundle_and_delete(basic_user: DATestUser) -> None:
    name = f"personal-mutate-{uuid4().hex[:6]}"
    skill = SkillManager.create_personal(basic_user, name=name)

    new_bundle = build_minimal_bundle(name, description="Updated personal desc")
    updated = SkillManager.replace_personal_bundle(skill, new_bundle, basic_user)
    assert updated.name == name
    assert updated.description == "Updated personal desc"
    assert updated.is_personal is True

    SkillManager.delete_personal(skill, basic_user)
    assert name not in _user_custom_names(basic_user)


def test_other_user_cannot_mutate_personal_skill(
    basic_user: DATestUser,
    other_basic_user: DATestUser,
) -> None:
    name = f"personal-guard-{uuid4().hex[:6]}"
    skill = SkillManager.create_personal(basic_user, name=name)

    new_bundle = build_minimal_bundle(name)
    with pytest.raises(httpx2.HTTPStatusError) as exc_info:
        SkillManager.replace_personal_bundle(skill, new_bundle, other_basic_user)
    assert exc_info.value.response.status_code == 404

    with pytest.raises(httpx2.HTTPStatusError) as exc_info:
        SkillManager.delete_personal(skill, other_basic_user)
    assert exc_info.value.response.status_code == 404

    # still intact for the owner
    assert name in _user_custom_names(basic_user)


def test_create_personal_skill_rejects_the_onyx_name_and_takes_a_built_in_name(
    basic_user: DATestUser,
) -> None:
    slack = SkillManager.create_personal(basic_user, name="slack")
    try:
        assert slack.name == "slack"
        with pytest.raises(httpx2.HTTPStatusError) as exc_info:
            SkillManager.create_personal(basic_user, name="onyx")
        response = exc_info.value.response
        assert response.status_code == 400
        body = response.json()
        detail = str(body.get("detail") or body)
        assert "reserved" in detail.lower()
    finally:
        SkillManager.delete_personal(slack, basic_user)


def test_duplicate_name_across_users(
    basic_user: DATestUser,
    other_basic_user: DATestUser,
) -> None:
    name = f"personal-dup-{uuid4().hex[:6]}"
    first = SkillManager.create_personal(basic_user, name=name)
    second = SkillManager.create_personal(other_basic_user, name=name)

    assert first.id != second.id
    assert first.enabled is True
    assert second.enabled is True


def test_a_shared_skill_with_the_name_of_an_own_skill_turns_on_too(
    basic_user: DATestUser,
    other_basic_user: DATestUser,
) -> None:
    name = f"personal-switch-{uuid4().hex[:6]}"
    first = SkillManager.create_personal(basic_user, name=name)
    # A skill of another user with the same name, shared with this user.
    second = SkillManager.create_personal(other_basic_user, name=name)
    SkillManager.share(
        second,
        other_basic_user,
        user_shares=[
            SkillUserShareRequest(
                user_id=UUID(basic_user.id), permission=SkillSharePermission.VIEWER
            )
        ],
    )
    assert first.enabled is True
    assert [
        skill.enabled
        for skill in SkillManager.list_for_user(basic_user).customs
        if skill.id == second.id
    ] == [False]
    # The sharer's handle: the local part of their email as one name segment.
    sharer = other_basic_user.email.split("@")[0].replace("_", "-")

    SkillManager.set_enabled(second, basic_user, True)
    matching = [
        skill
        for skill in SkillManager.list_for_user(basic_user).customs
        if skill.name == name
    ]
    assert len(matching) == 2
    assert all(skill.enabled and skill.name_in_use is None for skill in matching)
    listed = client.get(
        f"{API_SERVER_URL}/plugins/chat-skills", headers=basic_user.headers
    )
    listed.raise_for_status()
    assert {
        skill["plugin_id"]: skill["name"]
        for skill in listed.json()
        if skill["plugin_id"] in (str(first.id), str(second.id))
    } == {str(first.id): f"uploads:{name}", str(second.id): f"{sharer}:{name}"}
    second_listed = next(
        skill for skill in listed.json() if skill["plugin_id"] == str(second.id)
    )
    assert second_listed["source"] == other_basic_user.email


def test_personal_and_shared_skills_can_have_the_same_name(
    admin_user: DATestUser,
    basic_user: DATestUser,
) -> None:
    name = f"personal-shared-collision-{uuid4().hex[:6]}"
    shared = SkillManager.create_custom(admin_user, name=name, is_public=True)
    personal = SkillManager.create_personal(basic_user, name=name)

    assert shared.id != personal.id
    visible = [
        skill
        for skill in SkillManager.list_for_user(basic_user).customs
        if skill.name == name
    ]
    assert {skill.id for skill in visible} == {shared.id, personal.id}
    assert [skill.id for skill in visible if skill.enabled] == [personal.id]


def test_admin_can_hard_delete_personal_skill(
    admin_user: DATestUser,
    basic_user: DATestUser,
) -> None:
    """Admins can hard-delete any custom skill, mirroring agents/personas."""
    name = f"personal-admin-delete-{uuid4().hex[:6]}"
    skill = SkillManager.create_personal(basic_user, name=name)

    SkillManager.delete_custom(skill, admin_user)

    assert name not in _user_custom_names(basic_user)
    admin_names = [skill.name for skill in SkillManager.list_all(admin_user).customs]
    assert name not in admin_names


def test_owner_can_share_org_wide_and_retain_edit_permissions(
    basic_user: DATestUser,
    other_basic_user: DATestUser,
) -> None:
    name = f"personal-promote-{uuid4().hex[:6]}"
    skill = SkillManager.create_personal(basic_user, name=name)

    promoted = SkillManager.patch_personal(
        skill,
        basic_user,
        SkillPatchRequest(public_permission=SkillSharePermission.VIEWER),
    )
    assert promoted.public_permission is not None
    assert promoted.is_personal is False

    other_list = SkillManager.list_for_user(other_basic_user).customs
    visible = [skill for skill in other_list if skill.name == name]
    assert len(visible) == 1
    assert visible[0].is_personal is False

    new_bundle = build_minimal_bundle(name, description="Owner can still edit")
    updated = SkillManager.replace_personal_bundle(skill, new_bundle, basic_user)
    assert updated.name == name

    disabled = SkillManager.set_enabled(skill, basic_user, False)
    assert disabled.enabled is False


def test_owner_can_toggle_personal_skill(
    basic_user: DATestUser,
    other_basic_user: DATestUser,
) -> None:
    name = f"personal-toggle-{uuid4().hex[:6]}"
    skill = SkillManager.create_personal(basic_user, name=name)

    assert skill.enabled is True
    toggled = SkillManager.set_enabled(skill, basic_user, False)
    assert toggled.enabled is False
    assert toggled.is_personal is True

    # still listed for the owner (greyed out in the UI), enabled=False
    own = [
        skill
        for skill in SkillManager.list_for_user(basic_user).customs
        if skill.name == name
    ]
    assert len(own) == 1
    assert own[0].enabled is False

    # still invisible to everyone else
    assert name not in _user_custom_names(other_basic_user)
    with pytest.raises(httpx2.HTTPStatusError) as exc_info:
        SkillManager.set_enabled(skill, other_basic_user, True)
    assert exc_info.value.response.status_code == 404

    reenabled = SkillManager.set_enabled(skill, basic_user, True)
    assert reenabled.enabled is True


def test_user_enablement_is_independent(
    admin_user: DATestUser,
    basic_user: DATestUser,
) -> None:
    """One user's preference does not change another user's preference."""
    name = f"personal-admin-toggle-{uuid4().hex[:6]}"
    skill = SkillManager.create_personal(basic_user, name=name)
    SkillManager.patch_personal(
        skill,
        basic_user,
        SkillPatchRequest(public_permission=SkillSharePermission.VIEWER),
    )

    SkillManager.set_enabled(skill, admin_user, False)
    own = [
        skill
        for skill in SkillManager.list_for_user(basic_user).customs
        if skill.name == name
    ]
    assert len(own) == 1 and own[0].enabled is True

    admin_view = SkillManager.get_for_user(skill.id, admin_user)
    assert admin_view.enabled is False
