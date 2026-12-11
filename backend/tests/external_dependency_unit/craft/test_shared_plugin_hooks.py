from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.db import skill as skill_db
from onyx.db.enums import (
    PluginHooksPolicy,
    PluginInstallationPolicy,
    SkillSharePermission,
)
from onyx.db.models import PluginVersion, User, UserPluginPreference
from onyx.db.skill import set_skill_enabled_for_user, skill_user_states
from onyx.server.settings.models import Settings
from onyx.skills import hook_runtime
from tests.external_dependency_unit.craft.db_helpers import (
    make_skill,
    make_user,
    share_plugin_with_user,
)


def test_a_share_recipient_runs_new_hooks_only_after_turning_the_plugin_on(
    db_session: Session,
    test_user: User,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def use_policy(policy: PluginHooksPolicy) -> None:
        for module in (hook_runtime, skill_db):
            monkeypatch.setattr(
                module, "load_settings", lambda **_: Settings(plugin_hooks=policy)
            )

    author = make_user(db_session, standard_account=True)
    recipient = make_user(db_session, standard_account=True)
    plugin = make_skill(db_session, author_user_id=author.id)
    first = db_session.get(PluginVersion, plugin.current_version_id)
    assert first is not None
    first.hooks = [{"event": "PreToolUse", "type": "command", "command": "old"}]
    db_session.flush()
    share_plugin_with_user(
        db_session, plugin.id, recipient.id, SkillSharePermission.VIEWER
    )

    def turn_on(user: User, enabled: bool = True) -> None:
        set_skill_enabled_for_user(
            skill_id=plugin.id, enabled=enabled, user=user, db_session=db_session
        )

    def hooks_and_paused(user: User) -> tuple[list[str | None], bool]:
        db_session.expire_all()
        active = hook_runtime.active_plugin_hooks(user.id, db_session)
        state = skill_user_states(user, [plugin.id], db_session)[plugin.id]
        return [hook.hook.command for hook in active], state.hooks_paused

    use_policy(PluginHooksPolicy.ALL)
    turn_on(recipient)
    turn_on(author)
    assert hooks_and_paused(recipient) == (["old"], False)

    new = PluginVersion(
        id=uuid4(),
        plugin_id=plugin.id,
        version_number=2,
        bundle_file_id=f"bundle-{uuid4().hex}",
        bundle_sha256="1" * 64,
        is_valid=True,
        hooks=[{"event": "PreToolUse", "type": "command", "command": "new"}],
    )
    db_session.add(new)
    db_session.flush()
    plugin.current_version_id = new.id
    db_session.flush()

    assert hooks_and_paused(author) == (["new"], False)
    assert hooks_and_paused(recipient) == ([], True)
    use_policy(PluginHooksPolicy.OFF)
    assert hooks_and_paused(recipient) == ([], False)
    use_policy(PluginHooksPolicy.ALL)

    turn_on(recipient, False)
    turn_on(recipient)
    assert hooks_and_paused(recipient) == (["new"], False)


def test_a_user_without_a_share_is_pinned_to_the_published_version(
    db_session: Session,
    test_user: User,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The author has a newer draft. A user who turns on the published version
    and gets a share later does not run the draft's hooks."""
    for module in (hook_runtime, skill_db):
        monkeypatch.setattr(
            module,
            "load_settings",
            lambda **_: Settings(plugin_hooks=PluginHooksPolicy.ALL),
        )
    author = make_user(db_session, standard_account=True)
    reader = make_user(db_session, standard_account=True)
    plugin = make_skill(db_session, is_public=True, author_user_id=author.id)
    plugin.installation_policy = PluginInstallationPolicy.AVAILABLE
    published = plugin.current_version_id
    assert plugin.published_version_id == published
    draft = PluginVersion(
        id=uuid4(),
        plugin_id=plugin.id,
        version_number=2,
        bundle_file_id=f"bundle-{uuid4().hex}",
        bundle_sha256="1" * 64,
        is_valid=True,
        hooks=[{"event": "PreToolUse", "type": "command", "command": "draft"}],
    )
    db_session.add(draft)
    db_session.flush()
    plugin.current_version_id = draft.id
    db_session.flush()

    set_skill_enabled_for_user(
        skill_id=plugin.id, enabled=True, user=reader, db_session=db_session
    )
    preference = db_session.get(UserPluginPreference, (reader.id, plugin.id))
    assert preference is not None and preference.enabled_version_id == published

    share_plugin_with_user(
        db_session, plugin.id, reader.id, SkillSharePermission.VIEWER
    )
    db_session.expire_all()
    active = hook_runtime.active_plugin_hooks(reader.id, db_session)
    assert "draft" not in [hook.hook.command for hook in active]
    assert skill_user_states(reader, [plugin.id], db_session)[plugin.id].hooks_paused
