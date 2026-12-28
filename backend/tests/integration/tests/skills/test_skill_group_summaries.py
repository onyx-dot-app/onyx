"""Group summaries and group settings in the share and bulk dialogs."""

from onyx.db.enums import (
    PluginInstallationPolicy,
    SkillSharePermission,
)
from onyx.server.features.skill.models import (
    SkillGroupSummary,
)
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.skill import SkillManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.managers.user_group import UserGroupManager
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.skills.conftest import (
    listed_skills,
    promote_to_manager,
    unique_name,
    update_skill_sharing,
)


def _summaries(
    summaries: list[SkillGroupSummary],
) -> dict[int, tuple[SkillSharePermission | None, PluginInstallationPolicy | None]]:
    return {
        summary.group_id: (summary.permission, summary.installation_policy)
        for summary in summaries
    }


def test_group_summaries_follow_the_share_details_rule(
    admin_user: DATestUser,
) -> None:
    """An editor sees every group row, a scoped manager the rows of their
    groups, and a member none."""
    author = UserManager.create(name=unique_name("gs_author"))
    member = UserManager.create(name=unique_name("gs_member"))
    manager = UserManager.create(name=unique_name("gs_manager"))
    managed = UserGroupManager.create(
        admin_user, name=unique_name("gs-managed"), user_ids=[member.id, manager.id]
    )
    other = UserGroupManager.create(admin_user, name=unique_name("gs-other"))
    setting_only = UserGroupManager.create(admin_user, name=unique_name("gs-setting"))
    promote_to_manager(manager.id, managed.id)

    skill = SkillManager.create_custom(author)
    saved = update_skill_sharing(
        admin_user,
        skill.id,
        {
            "group_shares": [
                {"group_id": managed.id, "permission": "VIEWER"},
                {"group_id": other.id, "permission": "VIEWER"},
            ],
            "group_settings": [
                {"group_id": managed.id, "installation_policy": "DEFAULT"},
                {"group_id": setting_only.id, "installation_policy": "NOT_AVAILABLE"},
            ],
        },
    )
    expected = {
        managed.id: (SkillSharePermission.VIEWER, PluginInstallationPolicy.DEFAULT),
        other.id: (SkillSharePermission.VIEWER, None),
        setting_only.id: (None, PluginInstallationPolicy.NOT_AVAILABLE),
    }
    assert _summaries(saved.group_summaries) == expected
    # The setting-only row is not a share.
    assert {share.group_id for share in saved.group_shares} == {managed.id, other.id}

    assert _summaries(listed_skills(author)[skill.id].group_summaries) == expected
    assert _summaries(listed_skills(admin_user)[skill.id].group_summaries) == expected
    assert listed_skills(member)[skill.id].group_summaries == []
    manager_view = listed_skills(manager)[skill.id]
    assert manager_view.user_permission == "VIEWER"
    assert _summaries(manager_view.group_summaries) == {
        managed.id: expected[managed.id]
    }

    # In managed scope the manager may edit, but still sees only their groups.
    scoped = SkillManager.create_custom(author)
    update_skill_sharing(
        admin_user,
        scoped.id,
        {
            "group_shares": [{"group_id": managed.id, "permission": "VIEWER"}],
            "group_settings": [
                {"group_id": setting_only.id, "installation_policy": "NOT_AVAILABLE"}
            ],
        },
    )
    scoped_view = listed_skills(manager)[scoped.id]
    assert scoped_view.user_permission == "EDITOR"
    assert _summaries(scoped_view.group_summaries) == {
        managed.id: (SkillSharePermission.VIEWER, None)
    }


def test_group_settings_from_the_share_dialog(
    admin_user: DATestUser,
) -> None:
    """``group_settings`` adds a setting-only row, keeps a share, and null
    removes the setting; a row with no share is then gone."""
    author = UserManager.create(name=unique_name("gset_author"))
    member = UserManager.create(name=unique_name("gset_member"))
    group = UserGroupManager.create(
        admin_user, name=unique_name("gset-group"), user_ids=[member.id]
    )
    first = SkillManager.create_custom(author, is_public=True)
    second = SkillManager.create_custom(author, is_public=True)

    hidden = update_skill_sharing(
        admin_user,
        first.id,
        {
            "group_settings": [
                {"group_id": group.id, "installation_policy": "NOT_AVAILABLE"}
            ]
        },
    )
    assert _summaries(hidden.group_summaries) == {
        group.id: (None, PluginInstallationPolicy.NOT_AVAILABLE)
    }
    assert first.id not in listed_skills(member)

    cleared = update_skill_sharing(
        admin_user,
        first.id,
        {"group_settings": [{"group_id": group.id, "installation_policy": None}]},
    )
    assert cleared.group_summaries == []
    assert first.id in listed_skills(member)

    # Group settings are set one skill at a time; the bulk dialog has none.
    response = client.post(
        f"{API_SERVER_URL}/plugins/bulk",
        json={
            "action": "share",
            "skill_ids": [str(first.id), str(second.id)],
            "sharing": {
                "group_settings": [
                    {"group_id": group.id, "installation_policy": "REQUIRED"}
                ]
            },
        },
        headers=admin_user.headers,
    )
    assert response.status_code == 422

    update_skill_sharing(
        admin_user,
        first.id,
        {"group_settings": [{"group_id": group.id, "installation_policy": "REQUIRED"}]},
    )
    listed = listed_skills(member)
    assert listed[first.id].enabled and not listed[first.id].can_toggle
    assert _summaries(listed_skills(admin_user)[first.id].group_summaries) == {
        group.id: (None, PluginInstallationPolicy.REQUIRED)
    }
