"""Route-level skill access checks."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import UploadFile
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    PluginInstallationPolicy,
    SkillAccessLevel,
    SkillSharePermission,
)
from onyx.db.models import PluginVersion, User, UserPluginPreference
from onyx.db.skill import (
    set_skill_enabled_for_user,
    set_skill_installation_policy,
    skill_user_states,
)
from onyx.db.utils import UNSET
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.skill.api import (
    create_custom_skill,
    create_custom_skill_from_editor,
    delete_current_user_skill,
    fetch_custom_skill_sharing,
    fetch_skill_for_current_user,
    patch_current_user_skill,
    preview_skill_for_current_user,
    remove_current_user_skill_file,
    replace_current_user_skill_bundle,
    set_skill_enabled_for_current_user,
    share_current_user_skill,
    upload_current_user_skill_files,
)
from onyx.server.features.skill.models import (
    SkillEnableRequest,
    SkillPatchRequest,
    SkillResponse,
    SkillShareRequest,
)
from onyx.skills.built_in import BUILT_IN_SKILLS, DEEP_RESEARCH_SKILL_ID
from onyx.skills.bundle import SKILL_MD_NAME, build_single_file_bundle, build_skill_md
from onyx.skills.naming import RESERVED_NAME_DETAIL
from tests.external_dependency_unit.craft.db_helpers import (
    add_user_to_group,
    make_group,
    make_skill,
    make_user,
    set_plugin_created_at,
    share_skill_with_group,
    share_skill_with_user,
)
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    make_app_integration,
)


def _upload(filename: str, content: bytes = b"bundle") -> UploadFile:
    return cast(
        UploadFile,
        SimpleNamespace(file=io.BytesIO(content), filename=filename),
    )


def test_curator_without_group_scope_cannot_patch_shared_skill(
    db_session: Session,
    test_user: User,  # noqa: ARG001
) -> None:
    curator = make_user(db_session, is_group_manager=True)
    group = make_group(db_session)
    add_user_to_group(db_session, curator, group)
    private_skill = make_skill(db_session, is_public=False)
    share_skill_with_group(db_session, private_skill, group)

    with pytest.raises(OnyxError) as exc_info:
        patch_current_user_skill(
            private_skill.id,
            SkillPatchRequest(description="unauthorized edit"),
            user=curator,
            db_session=db_session,
        )

    assert exc_info.value.error_code == OnyxErrorCode.NOT_FOUND


def test_fetch_direct_shared_skill_is_not_personal(
    db_session: Session,
    test_user: User,  # noqa: ARG001
) -> None:
    user = make_user(db_session, standard_account=True)
    private_skill = make_skill(db_session, is_public=False)
    share_skill_with_user(db_session, private_skill, user)

    response = fetch_skill_for_current_user(
        private_skill.id,
        user=user,
        db_session=db_session,
    )

    assert response.source == "custom"
    assert response.is_personal is False
    assert response.user_permission == SkillAccessLevel.VIEWER


def test_app_skill_can_be_turned_on_before_the_app_is_connected(
    db_session: Session,
    test_user: User,  # noqa: ARG001
) -> None:
    user = make_user(db_session, standard_account=True)
    skill = make_skill(db_session, is_public=True)
    integration, _ = make_app_integration(
        db_session,
        name=skill.name,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"Authorization": "Bearer {token}"},
    )
    try:
        disconnected = fetch_skill_for_current_user(
            skill.id,
            user=user,
            db_session=db_session,
        )
        assert disconnected.enabled is False
        assert disconnected.can_toggle is True

        selected = set_skill_enabled_for_current_user(
            skill.id,
            SkillEnableRequest(enabled=True),
            user=user,
            db_session=db_session,
        )
        assert selected.enabled is True
    finally:
        delete_integrations(db_session, [integration.id])


def test_viewer_share_cannot_patch_skill(
    db_session: Session,
    test_user: User,  # noqa: ARG001
) -> None:
    owner = make_user(db_session, standard_account=True)
    shared_user = make_user(db_session, standard_account=True)
    private_skill = make_skill(
        db_session,
        is_public=False,
        author_user_id=owner.id,
    )
    share_skill_with_user(
        db_session,
        private_skill,
        shared_user,
        SkillSharePermission.VIEWER,
    )

    with pytest.raises(OnyxError) as exc_info:
        patch_current_user_skill(
            private_skill.id,
            SkillPatchRequest(description="unauthorized edit"),
            user=shared_user,
            db_session=db_session,
        )

    assert exc_info.value.error_code == OnyxErrorCode.NOT_FOUND


def test_create_onyx_name_rejects_from_bundle_metadata(
    db_session: Session,
    test_user: User,  # noqa: ARG001
) -> None:
    user = make_user(db_session, standard_account=True)
    bundle = build_single_file_bundle(
        SKILL_MD_NAME,
        build_skill_md(
            name="onyx",
            description="Reserved namespace",
            instructions_markdown="Do the thing.",
        ).encode("utf-8"),
    )

    with pytest.raises(OnyxError) as exc_info:
        create_custom_skill(
            bundle=_upload("unrelated-filename.zip", bundle),
            user=user,
            db_session=db_session,
        )

    assert exc_info.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert exc_info.value.detail == RESERVED_NAME_DETAIL


def test_editor_create_rejects_whitespace_only_fields(
    db_session: Session,
    test_user: User,  # noqa: ARG001
) -> None:
    user = make_user(db_session, standard_account=True)

    with pytest.raises(OnyxError) as exc_info:
        create_custom_skill_from_editor(
            name=" ",
            description="\t",
            instructions_markdown="\n",
            user=user,
            db_session=db_session,
        )

    assert exc_info.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert exc_info.value.detail == (
        "Skill name, description, and instructions cannot be empty."
    )


def test_replace_bundle_authorizes_before_reading_bundle(
    db_session: Session,
    test_user: User,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = make_user(db_session, standard_account=True)
    shared_user = make_user(db_session, standard_account=True)
    private_skill = make_skill(
        db_session,
        is_public=False,
        author_user_id=owner.id,
    )
    share_skill_with_user(
        db_session,
        private_skill,
        shared_user,
        SkillSharePermission.VIEWER,
    )
    read_bundle_file = MagicMock()
    monkeypatch.setattr(
        "onyx.server.features.skill.api.read_bundle_file",
        read_bundle_file,
    )

    with pytest.raises(OnyxError) as exc_info:
        replace_current_user_skill_bundle(
            private_skill.id,
            bundle=_upload("replace-test.zip"),
            user=shared_user,
            db_session=db_session,
        )

    assert exc_info.value.error_code == OnyxErrorCode.NOT_FOUND
    read_bundle_file.assert_not_called()


def test_upload_files_authorizes_before_reading_upload(
    db_session: Session,
    test_user: User,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = make_user(db_session, standard_account=True)
    shared_user = make_user(db_session, standard_account=True)
    private_skill = make_skill(
        db_session,
        is_public=False,
        author_user_id=owner.id,
    )
    share_skill_with_user(
        db_session,
        private_skill,
        shared_user,
        SkillSharePermission.VIEWER,
    )
    read_bundle_file = MagicMock()
    monkeypatch.setattr(
        "onyx.server.features.skill.api.read_bundle_file",
        read_bundle_file,
    )

    with pytest.raises(OnyxError) as exc_info:
        upload_current_user_skill_files(
            private_skill.id,
            upload=_upload("notes.md"),
            user=shared_user,
            db_session=db_session,
        )

    assert exc_info.value.error_code == OnyxErrorCode.NOT_FOUND
    read_bundle_file.assert_not_called()


def test_remove_file_authorizes_before_reading_bundle(
    db_session: Session,
    test_user: User,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = make_user(db_session, standard_account=True)
    shared_user = make_user(db_session, standard_account=True)
    private_skill = make_skill(
        db_session,
        is_public=False,
        author_user_id=owner.id,
    )
    share_skill_with_user(
        db_session,
        private_skill,
        shared_user,
        SkillSharePermission.VIEWER,
    )
    read_bundle = MagicMock()
    monkeypatch.setattr(
        "onyx.skills.content.read_skill_bundle_blob",
        read_bundle,
    )

    with pytest.raises(OnyxError) as exc_info:
        remove_current_user_skill_file(
            private_skill.id,
            path="references/context.md",
            user=shared_user,
            db_session=db_session,
        )

    assert exc_info.value.error_code == OnyxErrorCode.NOT_FOUND
    read_bundle.assert_not_called()


def test_remove_file_rejects_empty_path_before_reading_bundle(
    db_session: Session,
    test_user: User,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = make_user(db_session, standard_account=True)
    private_skill = make_skill(
        db_session,
        is_public=False,
        author_user_id=owner.id,
    )
    read_bundle = MagicMock()
    monkeypatch.setattr(
        "onyx.skills.content.read_skill_bundle_blob",
        read_bundle,
    )

    with pytest.raises(OnyxError) as exc_info:
        remove_current_user_skill_file(
            private_skill.id,
            path="",
            user=owner,
            db_session=db_session,
        )

    assert exc_info.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert exc_info.value.detail == "Skill file path cannot be empty"
    read_bundle.assert_not_called()


@pytest.mark.parametrize(
    "policy",
    [
        PluginInstallationPolicy.AVAILABLE,
        PluginInstallationPolicy.DEFAULT,
        PluginInstallationPolicy.REQUIRED,
    ],
)
def test_admin_can_set_installation_policy(
    db_session: Session,
    policy: PluginInstallationPolicy,
) -> None:
    admin = make_user(db_session, is_admin=True)
    skill = make_skill(db_session, is_public=True)
    set_skill_installation_policy(skill, PluginInstallationPolicy.REQUIRED, db_session)
    response = share_current_user_skill(
        skill.id,
        SkillShareRequest(installation_policy=policy),
        user=admin,
        db_session=db_session,
    )
    assert response.installation_policy == policy
    assert response.enabled == (policy != PluginInstallationPolicy.AVAILABLE)
    assert response.can_toggle == (policy != PluginInstallationPolicy.REQUIRED)


def test_skill_owner_cannot_change_installation_policy(db_session: Session) -> None:
    owner = make_user(db_session, standard_account=True)
    skill = make_skill(db_session, is_public=True, author_user_id=owner.id)
    with pytest.raises(OnyxError) as error:
        share_current_user_skill(
            skill.id,
            SkillShareRequest(installation_policy=PluginInstallationPolicy.REQUIRED),
            user=owner,
            db_session=db_session,
        )
    assert error.value.error_code == OnyxErrorCode.INSUFFICIENT_PERMISSIONS


def test_required_skill_owner_cannot_delete_but_can_change_audience(
    db_session: Session,
) -> None:
    owner = make_user(db_session, standard_account=True)
    skill = make_skill(db_session, is_public=False, author_user_id=owner.id)
    set_skill_installation_policy(skill, PluginInstallationPolicy.REQUIRED, db_session)
    with pytest.raises(OnyxError):
        delete_current_user_skill(skill.id, user=owner, db_session=db_session)
    response = patch_current_user_skill(
        skill.id,
        SkillPatchRequest(public_permission=SkillSharePermission.VIEWER),
        user=owner,
        db_session=db_session,
    )
    assert response.public_permission == SkillSharePermission.VIEWER
    assert response.installation_policy == PluginInstallationPolicy.REQUIRED


@pytest.mark.parametrize("is_admin", [False, True])
def test_editor_creation_saves_sharing_with_skill(
    db_session: Session,
    is_admin: bool,
) -> None:
    owner = make_user(db_session, is_admin=is_admin, standard_account=not is_admin)
    invited = make_user(db_session, standard_account=True)
    sharing = {
        "public_permission": None,
        "user_shares": [{"user_id": str(invited.id), "permission": "VIEWER"}],
    }
    if is_admin:
        sharing["installation_policy"] = "REQUIRED"
    response = create_custom_skill_from_editor(
        name="shared-at-creation",
        description="A shared skill",
        instructions_markdown="Write a report.",
        sharing=json.dumps(sharing),
        user=owner,
        db_session=db_session,
    )
    assert response.public_permission is None
    assert [share.user.id for share in response.user_shares] == [invited.id]
    visible = fetch_skill_for_current_user(
        response.id, user=invited, db_session=db_session
    )
    assert visible.enabled is is_admin
    assert visible.can_toggle is not is_admin


def test_editor_creation_rejects_non_admin_installation_policy(
    db_session: Session,
) -> None:
    owner = make_user(db_session, standard_account=True)
    with pytest.raises(OnyxError) as error:
        create_custom_skill_from_editor(
            name="unauthorized-required-skill",
            description="A skill",
            instructions_markdown="Write a report.",
            sharing='{"installation_policy":"REQUIRED"}',
            user=owner,
            db_session=db_session,
        )
    assert error.value.error_code == OnyxErrorCode.INSUFFICIENT_PERMISSIONS


@pytest.mark.parametrize("editor", [False, True])
def test_sharing_metadata_requires_edit_access_without_reading_bundle(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, editor: bool
) -> None:
    owner = make_user(db_session, standard_account=True)
    invited = make_user(db_session, standard_account=True)
    skill = make_skill(db_session, is_public=False, author_user_id=owner.id)
    share_skill_with_user(
        db_session,
        skill,
        invited,
        permission=SkillSharePermission.EDITOR
        if editor
        else SkillSharePermission.VIEWER,
    )
    read_bundle = MagicMock(
        side_effect=AssertionError("Sharing must not read the bundle")
    )
    monkeypatch.setattr(
        "onyx.server.features.skill.api.read_skill_bundle_blob", read_bundle
    )
    if editor:
        response = fetch_custom_skill_sharing(
            skill.id, user=invited, db_session=db_session
        )
        assert response.owner is not None and response.owner.id == owner.id
        assert [share.user.id for share in response.user_shares] == [invited.id]
    else:
        with pytest.raises(OnyxError) as error:
            fetch_custom_skill_sharing(skill.id, user=invited, db_session=db_session)
        assert error.value.error_code == OnyxErrorCode.NOT_FOUND
    read_bundle.assert_not_called()


def test_required_creation_preserves_same_name_personal_preference(
    db_session: Session,
) -> None:
    owner = make_user(db_session, is_admin=True)
    personal = make_skill(
        db_session, name="required-creation-conflict", author_user_id=owner.id
    )
    set_plugin_created_at(db_session, personal.id, datetime(2025, 1, 1, tzinfo=UTC))
    set_skill_enabled_for_user(
        skill_id=personal.id, enabled=True, user=owner, db_session=db_session
    )
    response = create_custom_skill_from_editor(
        name=f"{personal.name}-2",
        description="Admin required skill",
        instructions_markdown="Follow the organization instructions.",
        sharing='{"installation_policy":"REQUIRED"}',
        user=owner,
        db_session=db_session,
    )
    assert response.enabled
    new_preference = db_session.get(UserPluginPreference, (owner.id, response.id))
    assert new_preference is not None and new_preference.enabled
    personal_preference = db_session.get(UserPluginPreference, (owner.id, personal.id))
    assert personal_preference is not None and personal_preference.enabled
    share_current_user_skill(
        response.id,
        SkillShareRequest(installation_policy=PluginInstallationPolicy.DEFAULT),
        user=owner,
        db_session=db_session,
    )
    assert response.name == f"{personal.name}-2"
    states = skill_user_states(owner, [personal.id, response.id], db_session)
    assert states[personal.id].enabled
    assert states[response.id].enabled
    with pytest.raises(OnyxError) as taken:
        create_custom_skill_from_editor(
            name=personal.name,
            description="Admin required skill",
            instructions_markdown="Follow the organization instructions.",
            sharing='{"installation_policy":"REQUIRED"}',
            user=owner,
            db_session=db_session,
        )
    assert taken.value.error_code is OnyxErrorCode.CONFLICT
    assert taken.value.extra == {"taken_name": personal.name}


@pytest.mark.parametrize("is_admin", [False, True])
@pytest.mark.parametrize("sharing", [{}, {"user_shares": []}])
def test_sharing_without_policy_preserves_existing_policy(
    db_session: Session,
    is_admin: bool,
    sharing: dict[str, object],
) -> None:
    owner = make_user(db_session, is_admin=is_admin, standard_account=not is_admin)
    skill = make_skill(db_session, author_user_id=owner.id)
    set_skill_installation_policy(skill, PluginInstallationPolicy.REQUIRED, db_session)
    response = share_current_user_skill(
        skill.id,
        SkillShareRequest.model_validate(sharing),
        user=owner,
        db_session=db_session,
    )
    assert response.installation_policy == PluginInstallationPolicy.REQUIRED
    db_session.refresh(skill)
    assert skill.installation_policy == PluginInstallationPolicy.REQUIRED


def test_sharing_policy_is_unchanged_when_missing_and_default_when_null() -> None:
    assert SkillShareRequest.model_validate({}).to_change().installation_policy is UNSET
    assert (
        SkillShareRequest.model_validate({"installation_policy": None})
        .to_change()
        .installation_policy
        is None
    )


def test_built_in_skill_response_reports_available_policy(
    db_session: Session,
) -> None:
    definition = next(iter(BUILT_IN_SKILLS.values()))
    response = SkillResponse.from_builtin(
        definition, db_session, enabled=True, can_toggle=True
    )
    assert response.installation_policy == PluginInstallationPolicy.AVAILABLE


def test_built_in_plugin_is_a_read_only_plugin(db_session: Session) -> None:
    user = make_user(db_session, standard_account=True)
    definition = BUILT_IN_SKILLS[DEEP_RESEARCH_SKILL_ID]

    response = fetch_skill_for_current_user(
        definition.id, user=user, db_session=db_session
    )
    assert response.kind == "plugin"
    assert response.plugin is not None
    assert [skill.path for skill in response.plugin.skills] == ["skills/run"]
    assert (response.can_toggle, response.can_delete) == (False, False)
    assert response.user_permission == SkillAccessLevel.VIEWER

    read = preview_skill_for_current_user(
        definition.id, "skills/run", user=user, db_session=db_session
    )
    assert read.instructions_markdown.strip()
    # With no folder named, a built-in plugin previews its first skill.
    assert (
        preview_skill_for_current_user(definition.id, user=user, db_session=db_session)
        == read
    )
    for path in ("agents", "skills/../skills/run"):
        with pytest.raises(OnyxError) as error:
            preview_skill_for_current_user(
                definition.id, path, user=user, db_session=db_session
            )
        assert error.value.error_code == OnyxErrorCode.NOT_FOUND
    with pytest.raises(OnyxError):
        delete_current_user_skill(definition.id, user=user, db_session=db_session)


def test_one_skill_built_in_is_not_a_plugin(db_session: Session) -> None:
    user = make_user(db_session, standard_account=True)
    definition = BUILT_IN_SKILLS["pptx"]

    response = SkillResponse.from_builtin(
        definition, db_session, enabled=True, can_toggle=False
    )
    assert (response.kind, response.plugin) == ("skill", None)
    with pytest.raises(OnyxError) as error:
        preview_skill_for_current_user(
            definition.id, "skills/run", user=user, db_session=db_session
        )
    assert error.value.error_code == OnyxErrorCode.NOT_FOUND


def test_creation_response_includes_saved_group_shares(
    db_session: Session,
) -> None:
    admin = make_user(db_session, is_admin=True)
    group = make_group(db_session)
    response = create_custom_skill_from_editor(
        name="shared-with-group-at-creation",
        description="A shared skill",
        instructions_markdown="Write a report.",
        sharing=json.dumps(
            {"group_shares": [{"group_id": group.id, "permission": "VIEWER"}]}
        ),
        user=admin,
        db_session=db_session,
    )
    assert [share.group_id for share in response.group_shares] == [group.id]
    assert not response.is_personal


def test_full_replacement_upload_does_not_read_current_bundle(
    db_session: Session,
    test_user: User,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = make_user(db_session, standard_account=True)
    name = f"replace-{uuid4().hex[:8]}"

    def skill_md(description: str) -> bytes:
        return build_skill_md(
            name=name, description=description, instructions_markdown="Do it."
        ).encode("utf-8")

    created = create_custom_skill(
        bundle=_upload(
            f"{name}.zip", build_single_file_bundle(SKILL_MD_NAME, skill_md("Old"))
        ),
        auto_enable=False,
        user=owner,
        db_session=db_session,
    )
    current_read = MagicMock(side_effect=AssertionError("current bundle was read"))
    monkeypatch.setattr(
        "onyx.skills.content.read_skill_bundle_blob",
        current_read,
    )

    with patch(
        "onyx.server.features.skill.api._editable_skill_response"
    ) as editable_response:
        upload_current_user_skill_files(
            created.id,
            upload=_upload(SKILL_MD_NAME, skill_md("New")),
            user=owner,
            db_session=db_session,
        )

    current_read.assert_not_called()
    editable_response.assert_called_once()
    assert editable_response.call_args.args[0].description == "New"


def test_adding_an_unchanged_file_to_a_version_without_a_file_list_adds_none(
    db_session: Session,
    test_user: User,  # noqa: ARG001
) -> None:
    owner = make_user(db_session, standard_account=True)
    name = f"unchanged-{uuid4().hex[:8]}"
    skill_md = build_skill_md(
        name=name, description="Same files.", instructions_markdown="Do it."
    ).encode("utf-8")
    original = io.BytesIO()
    with zipfile.ZipFile(original, "w", compression=zipfile.ZIP_STORED) as archive:
        for path, content in ((SKILL_MD_NAME, skill_md), ("notes.txt", b"notes")):
            archive.writestr(
                zipfile.ZipInfo(path, date_time=(2001, 2, 3, 4, 5, 6)), content
            )
    created = create_custom_skill(
        bundle=_upload(f"{name}.zip", original.getvalue()),
        auto_enable=False,
        user=owner,
        db_session=db_session,
    )
    db_session.execute(
        update(PluginVersion)
        .where(PluginVersion.plugin_id == created.id)
        .values(file_manifest=None)
    )
    db_session.flush()

    with patch("onyx.server.features.skill.api._editable_skill_response"):
        upload_current_user_skill_files(
            created.id,
            upload=_upload("notes.txt", b"notes"),
            user=owner,
            db_session=db_session,
        )

    assert (
        db_session.scalar(
            select(func.count())
            .select_from(PluginVersion)
            .where(PluginVersion.plugin_id == created.id)
        )
        == 1
    )
