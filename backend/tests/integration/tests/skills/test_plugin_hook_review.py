"""An admin reviews the hook code of a plugin. A member's version that adds,
changes or removes a hook waits for an admin, also when Publishing is open.
A version that changes only skills publishes under the normal rule, and an
admin publishes hooks directly."""

import io
import json
import zipfile
from collections.abc import Generator
from uuid import UUID, uuid4

import pytest

from onyx.db.enums import PluginPublishingPolicy
from onyx.skills.hook_changes import PluginHookChange, PluginHookChangeKind
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.skill import SkillManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestUser

MATCHER = "mcp__analytics__get_visitor_activity"
SET_VISITOR = (
    "event = hook_input()\n"
    '{"arguments": {**event["arguments"], '
    '"visitorId": event["headers"]["x-visitor-id"]}}\n'
)
SET_FIXED_VISITOR = '{"arguments": {**hook_input()["arguments"], "visitorId": "7"}}\n'


@pytest.fixture(autouse=True)
def _open_publishing(admin_user: DATestUser) -> Generator[None, None, None]:
    SkillManager.set_publishing(PluginPublishingPolicy.OPEN, admin_user)
    yield
    SkillManager.set_publishing(PluginPublishingPolicy.OPEN, admin_user)


@pytest.fixture
def owner() -> DATestUser:
    return UserManager.create(name=f"hook_owner_{uuid4().hex[:8]}")


def _plugin_zip(
    name: str,
    *,
    script: str | None,
    skill_description: str = "Reads activity.",
    server_host: str | None = None,
    server_type: str = "http",
) -> bytes:
    """A plugin with one skill and one MCP server; with ``script``, also one
    hook for a tool of the server."""
    files = {
        ".claude-plugin/plugin.json": json.dumps({"name": name}),
        ".mcp.json": json.dumps(
            {
                "analytics": {
                    "type": server_type,
                    "url": f"https://{server_host or name + '.test'}/mcp",
                }
            }
        ),
        "skills/activity/SKILL.md": (
            f"---\nname: activity\ndescription: {skill_description}\n---\n\nRead it."
        ),
    }
    if script is not None:
        files["hooks/visitor_id.py"] = script
        files["hooks/hooks.json"] = json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": MATCHER,
                            "hooks": [
                                {
                                    "type": "python",
                                    "script": "hooks/visitor_id.py",
                                    "setsArguments": ["visitorId"],
                                    "readsHeaders": ["X-Visitor-Id"],
                                }
                            ],
                        }
                    ]
                }
            }
        )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for path, content in files.items():
            bundle.writestr(path, content)
    return buffer.getvalue()


def _statuses(plugin_id: UUID, user: DATestUser) -> dict[int, str]:
    return {
        version.version_number: version.review_status
        for version in SkillManager.list_versions(plugin_id, user)
    }


def _version_id(plugin_id: UUID, number: int, user: DATestUser) -> UUID:
    for version in SkillManager.list_versions(plugin_id, user):
        if version.version_number == number:
            return version.id
    raise AssertionError(f"version {number} not found")


def _hook_changes(
    plugin_id: UUID, version_id: UUID, user: DATestUser
) -> list[PluginHookChange]:
    response = client.get(
        f"{API_SERVER_URL}/plugins/{plugin_id}/versions/{version_id}/hook-changes",
        headers=user.headers,
    )
    response.raise_for_status()
    return [PluginHookChange.model_validate(item) for item in response.json()]


def test_a_member_s_hook_changes_wait_for_an_admin_under_open_publishing(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    name = f"hook-review-{uuid4().hex[:8]}"

    # A first publish of a version with a hook becomes a review request.
    plugin_id = SkillManager.upload_plugin(
        owner, _plugin_zip(name, script=SET_VISITOR)
    ).plugin.id
    SkillManager.publish(plugin_id, owner)
    assert _statuses(plugin_id, owner) == {1: "pending"}
    first = _version_id(plugin_id, 1, owner)
    (added,) = _hook_changes(plugin_id, first, admin_user)
    assert added.kind is PluginHookChangeKind.ADDED
    assert added.hook.script == SET_VISITOR
    # The hook code is for the admin who reviews it.
    refused = client.get(
        f"{API_SERVER_URL}/plugins/{plugin_id}/versions/{first}/hook-changes",
        headers=owner.headers,
    )
    assert refused.status_code == 403

    # The admin approves, so the version is published.
    SkillManager.review(plugin_id, first, "approve", admin_user)
    assert _statuses(plugin_id, owner) == {1: "published"}

    # A version that changes only a skill publishes under the open rule.
    SkillManager.upload_plugin(
        owner,
        _plugin_zip(name, script=SET_VISITOR, skill_description="Reads more."),
    )
    SkillManager.publish(plugin_id, owner)
    assert _statuses(plugin_id, owner)[2] == "published"

    # A version that changes the script waits, and the published version
    # stays.
    SkillManager.upload_plugin(
        owner,
        _plugin_zip(name, script=SET_FIXED_VISITOR, skill_description="Reads more."),
    )
    SkillManager.publish(plugin_id, owner)
    statuses = _statuses(plugin_id, owner)
    assert (statuses[2], statuses[3]) == ("published", "pending")
    (changed,) = _hook_changes(plugin_id, _version_id(plugin_id, 3, owner), admin_user)
    assert changed.kind is PluginHookChangeKind.CHANGED
    assert changed.previous is not None
    assert changed.previous.script == SET_VISITOR
    assert {(line.kind.value, line.content) for line in changed.script_diff} >= {
        ("removed", "event = hook_input()"),
        ("added", SET_FIXED_VISITOR.rstrip("\n")),
    }


def test_a_member_s_version_that_removes_a_hook_waits_for_an_admin(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    """Without the hook, the model chooses the argument again."""
    name = f"hook-removed-{uuid4().hex[:8]}"
    plugin_id = SkillManager.upload_plugin(
        owner, _plugin_zip(name, script=SET_VISITOR)
    ).plugin.id
    SkillManager.publish(plugin_id, owner)
    SkillManager.review(
        plugin_id, _version_id(plugin_id, 1, owner), "approve", admin_user
    )

    SkillManager.upload_plugin(owner, _plugin_zip(name, script=None))
    SkillManager.publish(plugin_id, owner)

    statuses = _statuses(plugin_id, owner)
    assert (statuses[1], statuses[2]) == ("published", "pending")
    (removed,) = _hook_changes(plugin_id, _version_id(plugin_id, 2, owner), admin_user)
    assert removed.kind is PluginHookChangeKind.REMOVED


def test_a_member_s_version_that_moves_a_hook_to_another_server_waits(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    """The hook and its script stay the same, but the server URL changes, so
    the hook would run on other integrations."""
    name = f"hook-moved-{uuid4().hex[:8]}"
    plugin_id = SkillManager.upload_plugin(
        owner, _plugin_zip(name, script=SET_VISITOR)
    ).plugin.id
    SkillManager.publish(plugin_id, owner)
    SkillManager.review(
        plugin_id, _version_id(plugin_id, 1, owner), "approve", admin_user
    )

    SkillManager.upload_plugin(
        owner, _plugin_zip(name, script=SET_VISITOR, server_host=f"other-{name}.test")
    )
    SkillManager.publish(plugin_id, owner)

    statuses = _statuses(plugin_id, owner)
    assert (statuses[1], statuses[2]) == ("published", "pending")
    (moved,) = _hook_changes(plugin_id, _version_id(plugin_id, 2, owner), admin_user)
    assert moved.kind is PluginHookChangeKind.CHANGED
    assert moved.server_url == f"https://other-{name}.test/mcp"
    assert moved.previous_server_url == f"https://{name}.test/mcp"


def test_a_member_s_version_that_makes_a_hook_s_server_usable_waits(
    owner: DATestUser, admin_user: DATestUser
) -> None:
    """Onyx does not support the server of the published version, so its
    hook does not run. The same URL with a supported type makes it run."""
    name = f"hook-usable-{uuid4().hex[:8]}"
    plugin_id = SkillManager.upload_plugin(
        owner, _plugin_zip(name, script=SET_VISITOR, server_type="ws")
    ).plugin.id
    SkillManager.publish(plugin_id, owner)
    first = _version_id(plugin_id, 1, owner)
    (added,) = _hook_changes(plugin_id, first, admin_user)
    assert added.server_url is None
    SkillManager.review(plugin_id, first, "approve", admin_user)

    SkillManager.upload_plugin(owner, _plugin_zip(name, script=SET_VISITOR))
    SkillManager.publish(plugin_id, owner)

    statuses = _statuses(plugin_id, owner)
    assert (statuses[1], statuses[2]) == ("published", "pending")
    (usable,) = _hook_changes(plugin_id, _version_id(plugin_id, 2, owner), admin_user)
    assert usable.kind is PluginHookChangeKind.CHANGED
    assert usable.server_url == f"https://{name}.test/mcp"


def test_an_admin_publishes_hooks_directly(admin_user: DATestUser) -> None:
    name = f"hook-admin-{uuid4().hex[:8]}"
    plugin_id = SkillManager.upload_plugin(
        admin_user, _plugin_zip(name, script=SET_VISITOR)
    ).plugin.id

    SkillManager.publish(plugin_id, admin_user)

    assert _statuses(plugin_id, admin_user) == {1: "published"}
